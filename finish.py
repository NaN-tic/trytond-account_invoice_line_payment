# The COPYRIGHT file at the top level of this repository contains the full
# copyright notices and license terms.
from collections import defaultdict
from decimal import Decimal

from trytond.exceptions import UserError
from trytond.i18n import gettext
from trytond.model import ModelView, fields
from trytond.pool import Pool
from trytond.pyson import Eval
from trytond.wizard import Button, StateTransition, StateView, Wizard
from trytond.modules.currency.fields import Monetary


class FinishReview(ModelView):
    'Review Payment Group Differences'
    __name__ = 'account.invoice.line.payment.group.finish.review'

    company = fields.Many2One('company.company', 'Company', readonly=True)
    currency = fields.Many2One('currency.currency', 'Currency', readonly=True)
    paid = Monetary('Total Paid', currency='currency', digits='currency',
        readonly=True)
    billed = Monetary('Total Billed', currency='currency', digits='currency',
        readonly=True)
    difference = Monetary('Difference', currency='currency', digits='currency',
        readonly=True)
    writeoff = fields.Many2One('account.move.reconcile.write_off', 'Write Off',
        required=True, domain=[('company', '=', Eval('company', -1))])
    date = fields.Date('Date', required=True)
    description = fields.Char('Description')


class Finish(Wizard):
    'Finish Payment Group'
    __name__ = 'account.invoice.line.payment.group.finish'
    start = StateTransition()
    review = StateView('account.invoice.line.payment.group.finish.review',
        'account_invoice_line_payment.finish_review_view_form', [
            Button('Cancel', 'end', 'tryton-cancel'),
            Button('Write Off and Finish', 'apply', 'tryton-ok', default=True),
            ])
    apply = StateTransition()

    def _differences(self):
        pool = Pool()
        Payment = pool.get('account.invoice.line.payment')
        Line = pool.get('account.invoice.line')
        group = self.record
        self.model.lock([group])
        if group.state != 'confirmed' or group.difference_move:
            raise UserError(gettext('account_invoice_line_payment.msg_confirm'))
        Payment.lock(group.payments)
        group.check_amount()
        Allocation = pool.get('account.invoice.line.payment.allocation')
        allocations = [a for p in group.payments for a in p.allocations]
        Allocation.lock(allocations)
        Line.lock({a.line for a in allocations})
        # A posted payment is already deducted from the line's balance.
        # Reserve each draft allocation once, even when the line is shared.
        by_line = defaultdict(list)
        for payment in group.payments:
            if not payment.allocations:
                raise UserError(gettext(
                        'account_invoice_line_payment.done_needs_line',
                        payment=payment.rec_name))
            if sum(a.amount for a in payment.allocations) != payment.amount:
                raise UserError(gettext(
                        'account_invoice_line_payment.msg_allocation_total'))
            for allocation in payment.allocations:
                by_line[allocation.line].append(allocation)
        differences = {}
        for line, allocations in by_line.items():
            amount = line.payment_amount - sum(a.amount for a in allocations
                if a.payment.state == 'draft')
            if amount:
                differences[max(allocations, key=lambda a: a.id)] = amount
        return differences

    @staticmethod
    def _balances(differences):
        balances = defaultdict(Decimal)
        for allocation, amount in differences.items():
            balances[allocation.line.invoice.account] += amount
        return {account: amount for account, amount in balances.items()
            if amount}

    def _finish(self, differences):
        Allocation = Pool().get('account.invoice.line.payment.allocation')
        writes = []
        for allocation, amount in differences.items():
            writes.extend(([allocation], {'adjustment': amount}))
        if writes:
            Allocation.write(*writes)
        self.model.done([self.record])
        return 'end'

    def transition_start(self):
        self.differences = self._differences()
        if self._balances(self.differences):
            return 'review'
        return self._finish(self.differences)

    def default_review(self, fields):
        group = self.record
        difference = sum(self.differences.values())
        return {
            'company': group.company.id,
            'currency': group.currency.id,
            'paid': group.move_line_amount,
            'billed': group.move_line_amount + difference,
            'difference': difference,
            'description': group.reference,
            'date': group.move_line.move.date,
            }

    def transition_apply(self):
        pool = Pool()
        Move = pool.get('account.move')
        group = self.record
        differences = self._differences()
        balances = self._balances(differences)
        if (not balances or self.review.paid != group.move_line_amount
                or self.review.difference != sum(differences.values())
                or self.review.writeoff.company != group.company):
            raise UserError(gettext('account_invoice_line_payment.msg_changed'))
        move = self._get_move(balances)
        move.save()
        Move.post([move])
        self.model.write([group], {'difference_move': move.id})
        return self._finish(differences)

    def _get_move(self, balances):
        pool = Pool()
        Move = pool.get('account.move')
        Line = pool.get('account.move.line')
        Period = pool.get('account.period')
        group = self.record
        writeoff = self.review.writeoff
        date = self.review.date
        move = Move(company=group.company, journal=writeoff.journal,
            date=date, period=Period.find(group.company, date=date),
            description=self.review.description, origin=str(group))
        # Clear each invoice account but only post the net loss or gain.
        sign = 1 if group.kind == 'customer' else -1
        entries = [(account, -sign * amount)
            for account, amount in balances.items()]
        net = sign * sum(balances.values())
        if net:
            counterpart = (writeoff.debit_account if net > 0
                else writeoff.credit_account)
            entries.append((counterpart, net))
        lines = []
        for account, debit in entries:
            lines.append(Line(account=account,
                    party=group.party if account.party_required else None,
                    debit=max(debit, Decimal(0)),
                    credit=max(-debit, Decimal(0)),
                    description=move.description))
        move.lines = lines
        return move
