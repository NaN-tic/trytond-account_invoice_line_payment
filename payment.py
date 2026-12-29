# The COPYRIGHT file at the top level of this repository contains the full
# copyright notices and license terms.
from collections import defaultdict
from io import StringIO
import csv
import datetime
from decimal import Decimal
from decimal import InvalidOperation
from itertools import chain
from sql.functions import Abs

from trytond.model import Workflow, ModelView, ModelSQL, fields, Unique
from trytond.pool import Pool, PoolMeta
from trytond.pyson import Eval, If, Bool
from trytond.transaction import Transaction
from trytond.wizard import Wizard, StateView, StateTransition, Button
from trytond.i18n import gettext
from trytond.exceptions import UserError
from trytond.modules.currency.fields import Monetary

__all__ = ['Move', 'Group', 'Payment', 'ImportPaymentsStart', 'ImportPayments',
    'CreateWriteOffMoveStart', 'CreateWriteOffMove']

KINDS = [
    ('customer', 'Customer'),
    ('supplier', 'Supplier'),
    ]
_STATES = {
    'readonly': Eval('state') != 'draft',
    }
_ZERO = Decimal(0)


class Move(metaclass=PoolMeta):
    __name__ = 'account.move'

    @classmethod
    def _get_origin(cls):
        return super(Move, cls)._get_origin() + [
            'account.invoice.line.payment', 'account.invoice.line.payment.group']


class Group(Workflow, ModelSQL, ModelView):
    'Invoice Line Payment Group'
    __name__ = 'account.invoice.line.payment.group'
    _rec_name = 'reference'
    reference = fields.Char('Reference', required=True, states=_STATES)
    party = fields.Many2One('party.party', 'Party', required=True,
        context={
            'company': Eval('company', -1),
            },
        states=_STATES)
    company = fields.Many2One('company.company', 'Company', required=True,
        states=_STATES,
        domain=[
            ('id', If(Eval('context', {}).contains('company'), '=', '!='),
                Eval('context', {}).get('company', -1)),
            ])
    currency = fields.Function(fields.Many2One('currency.currency',
        'Currency'), 'on_change_with_currency')
    kind = fields.Selection(KINDS, 'Kind', required=True, states=_STATES)
    payments = fields.One2Many('account.invoice.line.payment', 'group',
        'Payments', states=_STATES)
    move_line = fields.Many2One('account.move.line', 'Move Line',
        required=True,
        domain=[
            ('party', '=', Eval('party')),
            If(Eval('kind') == 'customer',
                ('credit', '>', 0),
                ('debit', '>', 0)
                )
            ],
        states=_STATES, ondelete='RESTRICT')
    difference_move = fields.Many2One('account.move', 'Difference Move',
        readonly=True, ondelete='RESTRICT',
        states={'invisible': ~Bool(Eval('difference_move'))})
    move_line_amount = fields.Function(Monetary('Move Line Amount',
            currency='currency', digits='currency'),
        'on_change_with_move_line_amount', searcher='search_move_line_amount')
    state = fields.Selection([
            ('draft', 'Draft'),
            ('confirmed', 'Confirmed'),
            ('done', 'Done'),
            ], 'State', required=True, readonly=True)

    @classmethod
    def __setup__(cls):
        super(Group, cls).__setup__()
        cls._transitions |= set((
                ('draft', 'confirmed'),
                ('confirmed', 'draft'),
                ('confirmed', 'done'),
                ('done', 'confirmed'),
                ))
        cls._buttons.update({
                'draft': {
                    'invisible': Eval('state') != 'confirmed',
                    'icon': 'tryton-clear',
                    },
                'confirm': {
                    'invisible': Eval('state') != 'draft',
                    'icon': 'tryton-forward',
                    },
                'finish': {
                    'invisible': Eval('state') != 'confirmed',
                    'icon': 'tryton-ok',
                    },
                'search_lines': {
                    'invisible': Eval('state') == 'done',
                    'icon': 'tryton-find',
                    },
                'import_payments': {
                    'invisible': Eval('state') != 'draft',
                    'icon': 'tryton-launch',
                    },
                })
        t = cls.__table__()
        cls._sql_constraints += [
            ('move_line_uniq', Unique(t, t.move_line), 'There can not be two '
                'Invoice Line Payment Groups with the same Move Line.'),
            ]

    @staticmethod
    def default_company():
        return Transaction().context.get('company')

    @staticmethod
    def default_currency():
        Company = Pool().get('company.company')
        if Transaction().context.get('company'):
            company = Company(Transaction().context['company'])
            return company.currency.id

    @staticmethod
    def default_state():
        return 'draft'

    @staticmethod
    def default_kind():
        return 'customer'

    @fields.depends('company')
    def on_change_with_currency(self, name=None):
        if self.company:
            return self.company.currency.id

    @fields.depends('move_line')
    def on_change_with_move_line_amount(self, name=None):
        if not self.move_line:
            return Decimal(0)
        return abs(self.move_line.debit - self.move_line.credit)

    @classmethod
    def search_move_line_amount(cls, name, clause):
        pool = Pool()
        MoveLine = pool.get('account.move.line')
        _, operator, value = clause
        Operator = fields.SQL_OPERATORS[operator]
        table = cls.__table__()
        move_line = MoveLine.__table__()

        main_amount = Abs(move_line.credit - move_line.debit)
        value = cls.move_line_amount.sql_format(value)

        query = table.join(move_line,
            condition=(table.move_line == move_line.id)).select(table.id,
                    where=Operator(main_amount, value))
        return [('id', 'in', query)]

    @classmethod
    def create(cls, vlist):
        pool = Pool()
        Sequence = pool.get('ir.sequence')

        vlist = [v.copy() for v in vlist]
        for values in vlist:
            if 'reference' not in values:
                values['reference'] = Sequence.get(
                    'account.invoice.line.payment.group')

        return super(Group, cls).create(vlist)

    @classmethod
    def copy(cls, groups, default=None):
        if default is None:
            default = {}
        else:
            default = default.copy()
        default.setdefault('move_line')
        default.setdefault('difference_move')
        default.setdefault('payments')
        return super(Group, cls).copy(groups, default=default)

    def check_amount(self):
        total = sum(p.amount for p in self.payments)
        if not self.payments or total != self.move_line_amount:
            raise UserError(gettext('account_invoice_line_payment.invalid_amounts',
                    amount=total, payment=self.rec_name,
                    move_line_amount=self.move_line_amount))

    @classmethod
    @ModelView.button
    @Workflow.transition('draft')
    def draft(cls, groups):
        pass

    @classmethod
    @ModelView.button
    @Workflow.transition('confirmed')
    def confirm(cls, groups):
        for group in groups:
            group.check_amount()

    @classmethod
    @ModelView.button_action('account_invoice_line_payment.wizard_finish')
    def finish(cls, groups):
        pass

    @classmethod
    @Workflow.transition('done')
    def done(cls, groups):
        Payment = Pool().get('account.invoice.line.payment')
        for group in groups:
            group.check_amount()
            drafts = [p for p in group.payments if p.state == 'draft']
            if drafts:
                Payment.done(drafts)
            # Some payments may already have been posted individually.
            if len(drafts) != len(group.payments):
                Payment.process_invoices(group.payments)

    @classmethod
    @Workflow.transition('confirmed')
    def reopen(cls, groups):
        pool = Pool()
        Move = pool.get('account.move')
        Allocation = pool.get('account.invoice.line.payment.allocation')
        Payment = pool.get('account.invoice.line.payment')
        for group in groups:
            if group.difference_move:
                Move.post([group.difference_move.cancel()])
                cls.write([group], {'difference_move': None})
            adjustments = [a for p in group.payments
                for a in p.allocations if a.adjustment]
            if adjustments:
                Allocation.write(adjustments, {'adjustment': None})
                Payment.process_invoices(group.payments)

    @classmethod
    @ModelView.button
    def search_lines(cls, groups):
        pool = Pool()
        Payment = pool.get('account.invoice.line.payment')
        payments = list(chain(*[g.payments for g in groups]))
        Payment.search_line(payments)

    @classmethod
    @ModelView.button_action(
        'account_invoice_line_payment.wizard_import_payments')
    def import_payments(cls, groups):
        pass

_STATES = {
    'readonly': Eval('state') != 'draft',
    }
_DEPENDS = ['state']


class Payment(Workflow, ModelSQL, ModelView):
    'Invoice Line Payment'
    __name__ = 'account.invoice.line.payment'
    company = fields.Function(fields.Many2One('company.company', 'Company'),
        'on_change_with_company', searcher='search_group_field')
    party = fields.Function(fields.Many2One('party.party', "Party",
        context={
            'company': Eval('company', -1),
            },
        depends=['company']),
        'on_change_with_party', searcher='search_group_field')
    kind = fields.Function(fields.Selection(KINDS, 'Kind'),
        'on_change_with_kind', searcher='search_group_field')
    currency = fields.Function(fields.Many2One('currency.currency',
        'Currency'), 'on_change_with_currency')
    date = fields.Date('Date', required=True, states=_STATES)
    amount = Monetary('Amount', currency='currency', digits='currency',
        required=True, states=_STATES)
    allocations = fields.One2Many('account.invoice.line.payment.allocation',
        'payment', 'Invoice Lines', states=_STATES)
    # Compatibility for callers assigning one line per payment.
    line = fields.Function(fields.Many2One('account.invoice.line', 'Line',
            states=_STATES), 'get_line', setter='set_line',
        searcher='search_line_field')
    description = fields.Char('Description', states=_STATES)
    group = fields.Many2One('account.invoice.line.payment.group', 'Group',
        required=True, ondelete='CASCADE', states={
            'editable': False,
            })
    difference = fields.Function(Monetary('Difference',
        currency='currency', digits='currency'), 'on_change_with_difference')
    difference_move = fields.Many2One('account.move', 'Diference Move',
        readonly=True,
        states={
            'invisible': ~Bool(Eval('difference_move')),
            },)
    state = fields.Selection([
            ('draft', 'Draft'),
            ('done', 'Done'),
            ], 'State', readonly=True)

    @classmethod
    def __setup__(cls):
        super(Payment, cls).__setup__()
        cls._order.insert(0, ('date', 'DESC'))
        cls._transitions |= set((
                ('draft', 'done'),
                ('done', 'draft'),
                ))
        cls._buttons.update({
                'draft': {
                    'invisible': Eval('state') != 'done',
                    'icon': 'tryton-back',
                    },
                'done': {
                    'invisible': Eval('state') != 'draft',
                    'icon': 'tryton-forward',
                    },
                'search_line': {
                    'invisible': Bool(Eval('allocations')),
                    'icon': 'tryton-find',
                    },
                'create_writeoff': {
                    'invisible': (Bool(Eval('difference_move') |
                            ~Bool(Eval('allocations')) | (Eval('state') == 'done'))
                        | ~(Eval('difference'))),
                    'icon': 'tryton-ok',
                    },
                })

    @staticmethod
    def default_company():
        return Transaction().context.get('company')

    @staticmethod
    def default_date():
        pool = Pool()
        Date = pool.get('ir.date')
        return Date.today()

    @staticmethod
    def default_state():
        return 'draft'

    @fields.depends('group', '_parent_group.kind')
    def on_change_with_kind(self, name=None):
        return self.group and self.group.kind

    @fields.depends('group', '_parent_group.party')
    def on_change_with_party(self, name=None):
        return self.group and self.group.party and self.group.party.id

    @fields.depends('group', '_parent_group.currency')
    def on_change_with_currency(self, name=None):
        return self.group and self.group.currency and self.group.currency.id

    def get_line(self, name):
        if len(self.allocations) == 1:
            return self.allocations[0].line.id

    @classmethod
    def search_line_field(cls, name, clause):
        return [('allocations.' + clause[0],) + tuple(clause[1:])]

    @classmethod
    def set_line(cls, payments, name, value):
        Allocation = Pool().get('account.invoice.line.payment.allocation')
        Allocation.delete([a for p in payments for a in p.allocations])
        if value:
            Allocation.create([dict(payment=p.id, line=value, amount=p.amount)
                    for p in payments])

    @fields.depends('allocations', 'amount', 'state')
    def on_change_with_difference(self, name=None):
        if not self.allocations or self.amount is None:
            return Decimal(0)
        if self.state == 'done':
            return sum(a.billed for a in self.allocations) - self.amount
        return sum(a.line.payment_amount for a in self.allocations
            if a.line) - self.amount

    @fields.depends('group', '_parent_group.company')
    def on_change_with_company(self, name=None):
        if self.group and self.group.company:
            return self.group.company.id

    @classmethod
    def search_group_field(cls, name, clause):
        return [('group.%s' % clause[0],) + tuple(clause[1:])]

    @classmethod
    def process_invoices(cls, payments):
        pool = Pool()
        Invoice = pool.get('account.invoice')
        invoices = list({a.line.invoice.id for p in payments
            for a in p.allocations if a.line.invoice})
        invoices = Invoice.browse(invoices)
        Invoice.process(invoices)

    @classmethod
    def delete(cls, payments):
        for payment in payments:
            if payment.state != 'draft':
                raise UserError(gettext('account_invoice_line_payment.delete_draft',
                    payment=payment.rec_name))
        super(Payment, cls).delete(payments)

    @classmethod
    @ModelView.button
    @Workflow.transition('draft')
    def draft(cls, payments):
        pool = Pool()
        Move = pool.get('account.move')
        Group = pool.get('account.invoice.line.payment.group')
        groups = set([p.group for p in payments])
        Group.reopen([g for g in groups if g.state == 'done'])
        moves = [p.difference_move for p in payments if p.difference_move]
        if moves:
            Move.draft(moves)
            Move.delete(moves)
        # Write state before processing
        cls.write(payments, {'state': 'draft'})
        cls.process_invoices(payments)

    @classmethod
    @ModelView.button
    @Workflow.transition('done')
    def done(cls, payments):
        pool = Pool()
        Move = pool.get('account.move')
        Line = pool.get('account.invoice.line')
        Line.lock({a.line for p in payments for a in p.allocations})
        moves = []
        allocated = defaultdict(Decimal)
        for payment in payments:
            for allocation in payment.allocations:
                allocated[allocation.line] += (
                    allocation.amount + (allocation.adjustment or _ZERO))
        for payment in payments:
            if not payment.allocations:
                raise UserError(gettext('account_invoice_line_payment.done_needs_line',
                    payment=payment.rec_name))
            if sum(a.amount for a in payment.allocations) != payment.amount:
                raise UserError(gettext(
                        'account_invoice_line_payment.msg_allocation_total'))
            for allocation in payment.allocations:
                line = allocation.line
                outstanding = line.payment_amount
                if (line.invoice.state != 'posted'
                        or line.invoice.party != payment.party
                        or line.invoice.company != payment.company
                        or line.invoice.currency != payment.currency
                        or (line.invoice.type == 'out') != (
                            payment.kind == 'customer')):
                    raise UserError(gettext(
                            'account_invoice_line_payment.msg_invalid_line'))
                if (not payment.difference_move
                        and (abs(allocated[line]) > abs(outstanding)
                            or allocated[line] * outstanding < 0)):
                    raise UserError(gettext(
                            'account_invoice_line_payment.different_amount',
                            payment=payment.rec_name,
                            difference=outstanding - allocated[line]))

            if payment.difference_move:
                moves.append(payment.difference_move)
        if moves:
            Move.post(moves)
        # Write state before processing
        cls.write(payments, {'state': 'done'})
        cls.process_invoices(payments)

    def get_difference_move(self, writeoff, date=None, description=None):
        pool = Pool()
        Period = pool.get('account.period')
        Move = pool.get('account.move')
        Line = pool.get('account.move.line')
        amount = self.difference
        if date is None:
            date = self.date
        accounts = {a.line.invoice.account for a in self.allocations}
        if len(accounts) != 1:
            raise UserError(gettext(
                    'account_invoice_line_payment.msg_different_accounts'))
        reconcile_account, = accounts
        reconcile_party = self.group.party
        if amount >= 0:
            account = writeoff.debit_account
        else:
            account = writeoff.credit_account
        move = Move()
        move.journal = writeoff.journal
        move.period = Period(Period.find(reconcile_account.company.id,
                date=date))
        move.date = date
        move.description = description
        move.origin = str(self)
        lines = []
        line = Line()
        line.account = reconcile_account
        line.party = (reconcile_party if reconcile_account.party_required
            else None)
        line.debit = amount < Decimal(0) and abs(amount) or Decimal(0)
        line.credit = amount > Decimal(0) and amount or Decimal(0)
        lines.append(line)
        line = Line()
        line.account = account
        line.party = reconcile_party if account.party_required else None
        line.debit = amount > Decimal(0) and amount or Decimal(0)
        line.credit = amount < Decimal(0) and abs(amount) or Decimal(0)
        lines.append(line)
        move.lines = lines
        return move

    def _invoice_line_search_domain(self):
        return [
            ('type', '=', 'line'),
            ('invoice.type', '=', 'out' if self.kind == 'customer' else 'in'),
            ('invoice.company', '=', self.company.id),
            ('invoice.party', '=', self.group.party.id),
            ('invoice.currency', '=', self.group.currency.id),
            ('invoice.state', '=', 'posted'),
            ]

    def _get_invoice_line(self, reserved):
        'Returns the invoice line for the current payment'
        pool = Pool()
        InvoiceLine = pool.get('account.invoice.line')
        domain = self._invoice_line_search_domain()
        lines = []
        for line in InvoiceLine.search(domain):
            if line.available_amount - reserved[line] == self.amount != 0:
                lines.append(line)
                if len(lines) > 1:
                    break
        if len(lines) == 1:
            return lines[0]

    @classmethod
    @ModelView.button
    def search_line(cls, payments):
        reserved = defaultdict(Decimal)
        to_write = []
        for payment in payments:
            if payment.allocations:
                continue
            line = payment._get_invoice_line(reserved)
            if line:
                reserved[line] += payment.amount
                to_write.extend(([payment], {
                            'line': line.id,
                            }))
        if to_write:
            cls.write(*to_write)

    @classmethod
    @ModelView.button_action(
        'account_invoice_line_payment.wizard_writeoff')
    def create_writeoff(cls, payments):
        pass

    def get_rec_name(self, name):
        parts = []
        if self.description:
            parts.append(self.description)
        if self.date is not None:
            parts.append(str(self.date))
        return ' — '.join(parts) or super().get_rec_name(name)

    @classmethod
    def search_rec_name(cls, name, clause):
        return [('description', *clause[1:])]


class ImportPaymentsStart(ModelView):
    'Import Payments Start'
    __name__ = 'account.invoice.line.payment.import.start'

    data = fields.Binary('File', required=True)
    confirm = fields.Boolean('Confirm group')

    @staticmethod
    def default_confirm():
        return True


class ImportPayments(Wizard):
    'Import Payments'
    __name__ = 'account.invoice.line.payment.import'
    start = StateView('account.invoice.line.payment.import.start',
        'account_invoice_line_payment.import_payments_start_view_form', [
            Button('Cancel', 'end', 'tryton-cancel'),
            Button('Import', 'import_', 'tryton-ok', default=True),
            ])
    import_ = StateTransition()

    def get_payment(self, row):
        pool = Pool()
        Payment = pool.get('account.invoice.line.payment')
        try:
            date, amount, description = row
        except ValueError as e:
            raise UserError(str(e))
        payment = Payment()

        try:
            date_args = list(map(int, date.split('/')))
        except ValueError as e:
            raise UserError(str(e))

        date_args.reverse()

        try:
            payment.date = datetime.date(*date_args)
        except TypeError as e:
            raise UserError(str(e))
        except ValueError as e:
            raise UserError(str(e))
        try:
            payment.amount = Decimal(str(amount.replace(',', '.')))
        except InvalidOperation as e:
            raise UserError(str(e))
        payment.description = description

        return payment

    def transition_import_(self):
        pool = Pool()
        Group = pool.get('account.invoice.line.payment.group')
        group = Group(Transaction().context['active_id'])
        try:
            data = self.start.data.decode('utf-8-sig')
            dialect = csv.Sniffer().sniff(data.partition('\n')[0],
                delimiters=',;\t|')
            reader = csv.reader(StringIO(data), dialect=dialect)
        except (UnicodeDecodeError, csv.Error):
            raise UserError(gettext('account_invoice_line_payment.csv_error'))
        next(reader)  # Skip header line
        payments = list(group.payments)
        for row in reader:
            if row:
                payments.append(self.get_payment(row))
        group.payments = payments
        group.save()
        Group.search_lines([group])
        if self.start.confirm:
            Group.confirm([group])
        return 'end'


class CreateWriteOffMoveStart(ModelView):
    'Create Write-Off Move'
    __name__ = 'account.invoice.line.payment.write-off.start'
    writeoff = fields.Many2One('account.move.reconcile.write_off', 'Journal',
        required=True)
    date = fields.Date('Date', required=True)
    amount = Monetary('Amount', digits='currency', currency='currency',
        readonly=True)
    currency = fields.Many2One('currency.currency', 'Currency', readonly=True)
    description = fields.Char('Description')


class CreateWriteOffMove(Wizard):
    'Create Write-Off Move'
    __name__ = 'account.invoice.line.payment.write-off'
    start = StateView('account.invoice.line.payment.write-off.start',
        'account_invoice_line_payment.writeoff_start_view_form', [
            Button('Cancel', 'end', 'tryton-cancel'),
            Button('Create', 'create_', 'tryton-ok', default=True),
            ])
    create_ = StateTransition()

    def default_start(self, fields):
        payment = self.get_payment()
        return {
            'date': payment.date,
            'amount': payment.difference,
            'currency': payment.currency.id if payment.currency else None,
            }

    def get_payment(self):
        pool = Pool()
        Payment = pool.get('account.invoice.line.payment')
        return Payment(Transaction().context['active_id'])

    def transition_create_(self):
        pool = Pool()
        Payment = pool.get('account.invoice.line.payment')
        payment = self.get_payment()
        move = payment.get_difference_move(self.start.writeoff,
            self.start.date, self.start.description)
        move.save()
        payment.difference_move = move
        payment.save()
        Payment.done([payment])
        return 'end'
