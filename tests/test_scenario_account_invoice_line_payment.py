import unittest
from decimal import Decimal

from proteus import Model, Wizard
from trytond.exceptions import UserError
from trytond.modules.account.tests.tools import (create_chart,
                                                 create_fiscalyear, create_tax,
                                                 get_accounts)
from trytond.modules.account_invoice.tests.tools import (
    create_payment_term, set_fiscalyear_invoice_sequences)
from trytond.modules.company.tests.tools import create_company, get_company
from trytond.tests.test_tryton import drop_db
from trytond.tests.tools import activate_modules


class Test(unittest.TestCase):

    def setUp(self):
        drop_db()
        super().setUp()

    def tearDown(self):
        drop_db()
        super().tearDown()

    def test(self):

        # Install account_invoice
        activate_modules('account_invoice_line_payment')

        # Create company
        _ = create_company()
        company = get_company()

        # Create fiscal year
        fiscalyear = set_fiscalyear_invoice_sequences(
            create_fiscalyear(company))
        fiscalyear.click('create_period')
        period = fiscalyear.periods[0]

        # Create chart of accounts
        _ = create_chart(company)
        accounts = get_accounts(company)
        revenue = accounts['revenue']
        expense = accounts['expense']
        receivable = accounts['receivable']
        cash = accounts['cash']

        # Create tax
        tax = create_tax(Decimal('.10'))
        tax.save()

        # Create customer
        Party = Model.get('party.party')
        customer = Party(name='Customer')
        customer.save()
        customer2 = Party(name='Customer2')
        customer2.save()

        # Create account category
        ProductCategory = Model.get('product.category')
        account_category = ProductCategory(name="Account Category")
        account_category.accounting = True
        account_category.account_expense = expense
        account_category.account_revenue = revenue
        account_category.customer_taxes.append(tax)
        account_category.save()

        # Create product
        ProductUom = Model.get('product.uom')
        unit, = ProductUom.find([('name', '=', 'Unit')])
        ProductTemplate = Model.get('product.template')
        Product = Model.get('product.product')
        product = Product()
        template = ProductTemplate()
        template.name = 'product'
        template.default_uom = unit
        template.type = 'service'
        template.list_price = Decimal('40')
        template.account_category = account_category
        template.save()
        product.template = template
        product.save()

        # Create payment term
        payment_term = create_payment_term()
        payment_term.save()

        # Create invoice
        Invoice = Model.get('account.invoice')
        invoice = Invoice(type='out')
        invoice.party = customer
        invoice.payment_term = payment_term
        line = invoice.lines.new()
        line.party = customer
        line.product = product
        line.quantity = 5
        line.unit_price = Decimal('40.0')
        line = invoice.lines.new()
        line.party = customer
        line.product = product
        line.quantity = 10
        line.unit_price = Decimal('40.0')
        self.assertEqual(invoice.untaxed_amount, Decimal('600.00'))
        self.assertEqual(invoice.tax_amount, Decimal('60.00'))
        self.assertEqual(invoice.total_amount, Decimal('660.00'))
        invoice.click('post')
        invoice.reload()
        self.assertEqual(invoice.state, 'posted')
        first_line, second_line = invoice.lines
        self.assertEqual(first_line.payment_amount, Decimal('220.00'))

        # Create a Move for the reconciling the first line
        Journal = Model.get('account.journal')
        Move = Model.get('account.move')
        MoveLine = Model.get('account.move.line')
        journal_cash, = Journal.find([
            ('code', '=', 'CASH'),
        ])
        move = Move()
        move.period = period
        move.journal = journal_cash
        move.date = period.start_date
        line = move.lines.new()
        line.account = cash
        line.debit = Decimal(440)
        line = move.lines.new()
        line.account = receivable
        line.credit = Decimal(440)
        line.party = customer
        move.save()
        move.click('post')
        customer_move, = MoveLine.find([
            ('move', '=', move.id),
            ('account', '=', receivable.id),
        ])

        # Create a payment group for the first line
        Group = Model.get('account.invoice.line.payment.group')
        group = Group()
        group.reference = '1'
        group.party = customer
        group.kind = 'customer'
        group.move_line = customer_move
        group.save()

        # A payment shared by two invoices must only reduce each invoice
        # by its own allocation, including tax. Reopening restores both.
        other = Invoice(type='out')
        other.party = customer
        other.payment_term = payment_term
        line = other.lines.new()
        line.party = customer
        line.product = product
        line.quantity = 5
        line.unit_price = Decimal('40.0')
        other.click('post')
        other.reload()
        payment = group.payments.new()
        payment.amount = Decimal(440)
        for line in (first_line, other.lines[0]):
            allocation = payment.allocations.new()
            allocation.line = line
        group.save()
        payment, = group.payments
        payment.click('done')
        invoice.reload()
        other.reload()
        self.assertEqual(invoice.amount_to_pay, Decimal('440.00'))
        self.assertEqual(other.state, 'paid')
        payment.click('draft')
        invoice.reload()
        other.reload()
        self.assertEqual(invoice.amount_to_pay, Decimal('660.00'))
        self.assertEqual(other.amount_to_pay, Decimal('220.00'))

        # The legacy single-line setter replaces both allocations.
        group.reload()
        payment, = group.payments
        payment.line = second_line
        group.save()
        payment, = group.payments
        payment.click('done')
        group.reload()
        self.assertEqual(group.state, 'draft')
        group.click('confirm')
        group.click('finish')
        group.reload()
        self.assertEqual(group.state, 'done')
        second_line.reload()
        self.assertEqual(second_line.payment_amount, Decimal('0.00'))
        invoice.reload()
        self.assertEqual(invoice.amount_to_pay, Decimal('220.00'))

        # Create a Move for the reconciling the second line
        move = Move()
        move.period = period
        move.journal = journal_cash
        move.date = period.start_date
        line = move.lines.new()
        line.account = cash
        line.debit = Decimal(220)
        line = move.lines.new()
        line.account = receivable
        line.credit = Decimal(220)
        line.party = customer
        move.save()
        move.click('post')
        customer_move, = MoveLine.find([
            ('move', '=', move.id),
            ('account', '=', receivable.id),
        ])

        # Create a payment group for the remaining line
        group = Group()
        group.reference = '2'
        group.party = customer
        group.kind = 'customer'
        group.move_line = customer_move
        first_payment = group.payments.new()
        first_payment.amount = Decimal(120)
        first_payment.line = first_line
        second_payment = group.payments.new()
        second_payment.amount = Decimal(100)
        group.save()
        first_payment, second_payment = group.payments
        self.assertEqual(first_line.payment_amount, Decimal('220.00'))
        first_payment.click('done')
        first_line.reload()
        self.assertEqual(first_line.payment_amount, Decimal('100.00'))
        second_payment.amount = Decimal(101)
        second_payment.line = first_line
        with self.assertRaisesRegex(UserError, 'available amount'):
            second_payment.save()
        second_payment.reload()
        second_payment.line = first_line
        second_payment.save()
        first_line.reload()
        self.assertEqual(first_line.available_amount, Decimal(0))
        group.reload()
        group.click('confirm')
        group.click('finish')
        group.reload()
        self.assertEqual(group.state, 'done')

        # Check that the invoice is reconciled
        invoice.reload()
        self.assertEqual(invoice.amount_to_pay, Decimal('0.0'))
        self.assertEqual(invoice.state, 'paid')

        # Create invoice to be partialy reconciled
        invoice = Invoice(type='out')
        invoice.party = customer
        invoice.payment_term = payment_term
        line = invoice.lines.new()
        line.party = customer
        line.product = product
        line.quantity = 5
        line.unit_price = Decimal('40.0')
        self.assertEqual(invoice.untaxed_amount, Decimal('200.00'))
        self.assertEqual(invoice.tax_amount, Decimal('20.00'))
        self.assertEqual(invoice.total_amount, Decimal('220.00'))
        invoice.click('post')
        invoice.reload()
        self.assertEqual(invoice.state, 'posted')
        first_line, = invoice.lines

        # Create a Move for the reconciling the first line
        move = Move()
        move.period = period
        move.journal = journal_cash
        move.date = period.start_date
        line = move.lines.new()
        line.account = cash
        line.debit = Decimal(200)
        line = move.lines.new()
        line.account = receivable
        line.credit = Decimal(200)
        line.party = customer
        move.save()
        move.click('post')
        customer_move, = MoveLine.find([
            ('move', '=', move.id),
            ('account', '=', receivable.id),
        ])

        # Create a payment group for reconciling with write-off
        group = Group()
        group.reference = '3'
        group.party = customer
        group.kind = 'customer'
        group.move_line = customer_move
        first_payment = group.payments.new()
        first_payment.amount = Decimal(200)
        group.click('confirm')
        with self.assertRaises(UserError):
            group.click('finish')
        group.reload()
        self.assertEqual(group.state, 'confirmed')
        journal_writeoff = Journal(name='Write-Off', type='write-off')
        journal_writeoff.save()
        WriteOff = Model.get('account.move.reconcile.write_off')
        writeoff_method = WriteOff()
        writeoff_method.name = 'Writeoff'
        writeoff_method.journal = journal_writeoff
        writeoff_method.credit_account = revenue
        writeoff_method.debit_account = expense
        writeoff_method.save()
        # An overpayment posts a gain to the credit account.
        smaller = Invoice(type='out')
        smaller.party = customer
        smaller.payment_term = payment_term
        line = smaller.lines.new()
        line.party = customer
        line.product = product
        line.quantity = 4
        line.unit_price = Decimal(40)
        smaller.click('post')
        smaller.reload()
        first_payment, = group.payments
        first_payment.line = smaller.lines[0]
        first_payment.save()
        InvoiceLine = Model.get('account.invoice.line')
        self.assertFalse(InvoiceLine.find([('invoice', '=', smaller.id),
                    ('available_amount', '!=', 0)]))
        review = group.click('finish')
        self.assertEqual(review.form.difference, Decimal(-24))
        review.form.writeoff = writeoff_method
        review.execute('apply')
        group.reload()
        self.assertEqual(sum(l.credit for l in group.difference_move.lines
                if l.account == revenue), Decimal(24))
        smaller.reload()
        self.assertEqual(smaller.state, 'paid')
        first_payment, = group.payments
        first_payment.click('draft')
        smaller.reload()
        self.assertEqual(smaller.amount_to_pay, Decimal(176))

        # The group wizard must count the shared invoice line only once.
        group.reload()
        group.click('draft')
        first_payment, = group.payments
        first_payment.amount = Decimal(120)
        first_payment.line = first_line
        second_payment = group.payments.new()
        second_payment.amount = Decimal(80)
        second_payment.line = first_line
        group.click('confirm')
        review = group.click('finish')
        self.assertEqual(review.form.paid, Decimal(200))
        self.assertEqual(review.form.billed, Decimal(220))
        self.assertEqual(review.form.difference, Decimal(20))
        review.execute('end')
        group.reload()
        self.assertEqual(group.state, 'confirmed')
        self.assertTrue(all(p.state == 'draft' for p in group.payments))
        review = group.click('finish')
        review.form.writeoff = writeoff_method
        review.execute('apply')
        group.reload()
        self.assertEqual(group.state, 'done')
        self.assertTrue(all(p.state == 'done' for p in group.payments))
        self.assertEqual(group.difference_move.state, 'posted')
        self.assertEqual(sum(l.debit for l in group.difference_move.lines
                if l.account == expense), Decimal(20))
        invoice.reload()
        self.assertEqual(invoice.state, 'paid')

        # Reopening reverses the group adjustment, not the other payment.
        first_payment, second_payment = group.payments
        first_payment.click('draft')
        group.reload()
        self.assertEqual(group.state, 'confirmed')
        self.assertFalse(group.difference_move)
        invoice.reload()
        self.assertEqual(invoice.amount_to_pay, Decimal(140))
        writeoff = Wizard('account.invoice.line.payment.write-off',
                          [first_payment])
        self.assertEqual(writeoff.form.amount, Decimal('20.00'))
        writeoff.form.writeoff = writeoff_method
        writeoff.form.description = 'Write off'
        writeoff.execute('create_')
        group.reload()
        self.assertEqual(group.state, 'confirmed')
        group.click('finish')
        group.reload()
        self.assertEqual(group.state, 'done')

        # Check that the invoice is reconciled
        invoice.reload()
        self.assertEqual(invoice.state, 'paid')

        self.assertFalse(InvoiceLine.find([('invoice', '=', invoice.id),
                    ('available_amount', '!=', 0)]))

        # Upgrade party lines when create or write an invoice
        invoice = Invoice(type='out')
        invoice.party = customer
        invoice.payment_term = payment_term
        line = invoice.lines.new()
        line.party = customer
        line.product = product
        line.quantity = 5
        line.unit_price = Decimal('40.0')
        invoice.save()
        line, = invoice.lines
        self.assertEqual(line.party, invoice.party)
        invoice.party = customer2
        invoice.save()
        line, = invoice.lines
        self.assertEqual(line.party, invoice.party)
