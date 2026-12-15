# The COPYRIGHT file at the top level of this repository contains the full
# copyright notices and license terms.
from decimal import Decimal

from sql import Null
from trytond import backend
from trytond.exceptions import UserError
from trytond.i18n import gettext
from trytond.model import ModelSQL, ModelView, Unique, fields
from trytond.pool import Pool
from trytond.pyson import Eval, If
from trytond.transaction import Transaction
from trytond.wizard import Button, StateTransition, StateView, Wizard
from trytond.modules.currency.fields import Monetary


LINE_DOMAIN = [
    ('type', '=', 'line'),
    ('invoice.type', '=', If(Eval('kind') == 'customer', 'out', 'in')),
    ('invoice.party', '=', Eval('party')),
    ('invoice.currency', '=', Eval('currency')),
    ('invoice.company', '=', Eval('company')),
    ]


class Allocation(ModelSQL, ModelView):
    'Invoice Line Payment Allocation'
    __name__ = 'account.invoice.line.payment.allocation'
    payment = fields.Many2One('account.invoice.line.payment', 'Payment',
        required=True, ondelete='CASCADE')
    line = fields.Many2One('account.invoice.line', 'Line', required=True,
        ondelete='RESTRICT', domain=LINE_DOMAIN)
    adjustment = Monetary('Group Adjustment', currency='currency',
        digits='currency', readonly=True)
    amount = Monetary('Allocated Amount', currency='currency',
        digits='currency', required=True)
    currency = fields.Function(fields.Many2One('currency.currency', 'Currency'),
        'on_change_with_currency')
    company = fields.Function(fields.Many2One('company.company', 'Company'),
        'on_change_with_company')
    party = fields.Function(fields.Many2One('party.party', 'Party',
            context={'company': Eval('company', -1)}),
        'on_change_with_party')
    kind = fields.Function(fields.Char('Kind'), 'on_change_with_kind')
    billed = fields.Function(Monetary('Billed Amount', currency='currency',
            digits='currency'), 'on_change_with_billed')

    @classmethod
    def __setup__(cls):
        super().__setup__()
        cls.__access__.add('payment')
        table = cls.__table__()
        cls._sql_constraints.append(('line_unique',
                Unique(table, table.payment, table.line),
                'account_invoice_line_payment.msg_duplicate_line'))

    @classmethod
    def __register__(cls, module_name):
        Payment = Pool().get('account.invoice.line.payment')
        migrate = (not backend.TableHandler.table_exist(cls._table)
            and Payment.__table_handler__(module_name).column_exist('line'))
        super().__register__(module_name)
        if migrate:
            table = cls.__table__()
            old = Payment.__table__()
            cursor = Transaction().connection.cursor()
            cursor.execute(*table.insert(
                    [table.payment, table.line, table.amount,
                        table.create_uid, table.create_date],
                    old.select(old.id, old.line, old.amount, old.create_uid,
                        old.create_date, where=old.line != Null)))
            Payment.__table_handler__(module_name).drop_column('line')

    @fields.depends('payment', '_parent_payment.currency')
    def on_change_with_currency(self, name=None):
        return self.payment and self.payment.currency

    @fields.depends('payment', '_parent_payment.company')
    def on_change_with_company(self, name=None):
        return self.payment and self.payment.company

    @fields.depends('payment', '_parent_payment.party')
    def on_change_with_party(self, name=None):
        return self.payment and self.payment.party

    @fields.depends('payment', '_parent_payment.kind')
    def on_change_with_kind(self, name=None):
        return self.payment and self.payment.kind

    @fields.depends('line', '_parent_line.amount')
    def on_change_with_billed(self, name=None):
        if self.line:
            return self.line.amount + self.line.tax_amount

    @property
    def billed_share(self):
        # Legacy payments may have been closed without recording an
        # adjustment. Assign any residual only once across shared payments.
        group = self.payment.group
        shares = [a for a in self.line.allocations
            if a.payment.group == group or a.payment.state == 'done']
        if len(shares) == 1:
            return self.billed
        last = max(shares, key=lambda a: (
                a.payment.group.state != 'done', a.id))
        if self != last:
            return self.amount + (self.adjustment or Decimal(0))
        return self.billed - sum(a.amount + (a.adjustment or Decimal(0))
            for a in shares if a != self)

    @fields.depends('line', '_parent_line.payment_amount',
        'payment', '_parent_payment.amount',
        '_parent_payment.allocations')
    def on_change_line(self):
        if self.line and self.payment:
            remaining = (self.payment.amount or Decimal(0)) - sum(
                a.amount or Decimal(0) for a in self.payment.allocations
                if a.id != self.id)
            pending = self.line.payment_amount - sum(
                a.amount for a in self.line.allocations
                if a.payment.state == 'draft' and a.payment != self.payment)
            if pending < 0:
                self.amount = max(pending, min(remaining, Decimal(0)))
            else:
                self.amount = min(pending, max(remaining, Decimal(0)))

    @classmethod
    def check_modification(cls, mode, records, values=None, external=False):
        super().check_modification(mode, records, values, external=external)
        if mode == 'create' and any(r.adjustment for r in records):
            raise UserError(gettext('account_invoice_line_payment.msg_draft'))
        if mode == 'write' and values and 'adjustment' in values:
            if not external and set(values) == {'adjustment'}:
                return
            raise UserError(gettext('account_invoice_line_payment.msg_draft'))
        payments = {r.payment for r in records}
        if mode == 'write' and values and values.get('payment'):
            Payment = Pool().get('account.invoice.line.payment')
            payments.add(Payment(values['payment']))
        if any(p.state != 'draft' for p in payments):
            raise UserError(gettext('account_invoice_line_payment.msg_draft'))


class AddLinesStart(ModelView):
    'Add Invoice Lines'
    __name__ = 'account.invoice.line.payment.add.start'
    party = fields.Many2One('party.party', 'Party', readonly=True,
        context={'company': Eval('company', -1)})
    currency = fields.Many2One('currency.currency', 'Currency', readonly=True)
    company = fields.Many2One('company.company', 'Company', readonly=True)
    kind = fields.Char('Kind', readonly=True)
    lines = fields.Many2Many('account.invoice.line', None, None,
        'Invoice Lines', required=True, domain=LINE_DOMAIN)


class AddLines(Wizard):
    'Add Invoice Lines'
    __name__ = 'account.invoice.line.payment.add'
    start = StateView('account.invoice.line.payment.add.start',
        'account_invoice_line_payment.add_lines_view_form', [
            Button('Cancel', 'end', 'tryton-cancel'),
            Button('Add', 'add', 'tryton-ok', default=True),
            ])
    add = StateTransition()

    def default_start(self, fields):
        group = self.record
        return dict(party=group.party.id, company=group.company.id,
            currency=group.currency.id, kind=group.kind)

    def transition_add(self):
        Payment = Pool().get('account.invoice.line.payment')
        group = self.record
        if group.state != 'draft':
            raise UserError(gettext('account_invoice_line_payment.msg_draft'))
        Payment.create([{
                    'group': group.id,
                    'date': group.move_line.move.date,
                    'amount': line.available_amount,
                    'line': line.id,
                    } for line in self.start.lines])
        return 'end'
