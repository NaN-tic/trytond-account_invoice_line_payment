# The COPYRIGHT file at the top level of this repository contains the full
# copyright notices and license terms.
from trytond.pool import Pool
from . import allocation
from . import finish
from . import invoice
from . import payment
from . import party


def register():
    Pool.register(
        payment.Move,
        payment.Group,
        payment.Payment,
        allocation.Allocation,
        finish.FinishReview,
        invoice.Invoice,
        invoice.InvoiceLine,
        payment.ImportPaymentsStart,
        payment.CreateWriteOffMoveStart,
        module='account_invoice_line_payment', type_='model')
    Pool.register(
        finish.Finish,
        payment.ImportPayments,
        payment.CreateWriteOffMove,
        party.PartyReplace,
        module='account_invoice_line_payment', type_='wizard')
