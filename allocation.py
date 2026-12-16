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
from trytond.modules.currency.fields import Monetary


# A new One2Many row has a parent but the client skips the inverse field
# when setting defaults, so its on_change_with values may still be empty.
_PAYMENT = Eval('_parent_payment', {})
LINE_DOMAIN = [
    ('type', '=', 'line'),
    ('invoice.type', '=', If(_PAYMENT.get('kind') == 'customer', 'out', 'in')),
    ('invoice.party', '=', _PAYMENT.get('party', -1)),
    ('invoice.currency', '=', _PAYMENT.get('currency', -1)),
    ('invoice.company', '=', _PAYMENT.get('company', -1)),
    ]


class Allocation(ModelSQL, ModelView):
    'Invoice Line Payment Allocation'
    __name__ = 'account.invoice.line.payment.allocation'
    payment = fields.Many2One('account.invoice.line.payment', 'Payment',
        required=True, ondelete='CASCADE')
    line = fields.Many2One('account.invoice.line', 'Line', required=True,
        ondelete='RESTRICT', domain=LINE_DOMAIN + [
            ['OR', ('allocations', '=', Eval('id', -1)),
                ('available_amount', '!=', 0)],
            ])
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
    def validate_fields(cls, records, field_names):
        super().validate_fields(records, field_names)
        if field_names and not (field_names & {'line', 'amount', 'payment'}):
            return
        Line = Pool().get('account.invoice.line')
        lines = {a.line for a in records}
        Line.lock(lines)
        for line in lines:
            # A single payment may generate a gain on completion. Shared
            # lines must respect the balance, including draft reservations.
            if len(line.allocations) == 1:
                continue
            outstanding = line.payment_amount
            drafts = [a.amount for a in line.allocations
                if a.payment.state == 'draft']
            if (outstanding * line.amount <= 0
                    or any(amount * outstanding <= 0 for amount in drafts)
                    or abs(sum(drafts)) > abs(outstanding)):
                raise UserError(gettext(
                        'account_invoice_line_payment.msg_line_unavailable',
                        line=line.rec_name))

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
