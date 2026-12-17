"""Resolve a single sale against the currently available, account-scoped lots."""
from decimal import Decimal, localcontext
from typing import NamedTuple

from quant.portfolio_contracts import SellAction


class SaleSlice(NamedTuple):
    lot_id: str
    quantity: Decimal
    fees: Decimal


def allocate_sale(lots: dict[str, dict], sale: SellAction) -> list[SaleSlice]:
    if sale.lotId:
        if sale.lotId not in lots:
            raise ValueError('Unknown lot for this user')
        candidates = [lots[sale.lotId]]
    elif sale.sourceLotId:
        candidates = [lot for lot in lots.values()
                      if lot['account'] == sale.account and lot.get('sourceLotId') == sale.sourceLotId]
        if len(candidates) != 1:
            raise ValueError('Source lot selector must match exactly one active lot in the account')
    else:
        candidates = [lot for lot in lots.values()
                      if lot['account'] == sale.account and lot['symbol'] == sale.symbol]
        candidates.sort(key=lambda lot: (lot.get('acquired') is None, lot.get('acquired') or '', lot['id']))
        if not candidates:
            raise ValueError('FIFO sale requires owned lots for the symbol in the account')

    with localcontext() as context:
        context.prec = 60
        if sale.fees > sale.quantity * sale.unitPrice:
            raise ValueError('Sale fees exceed proceeds')
        remaining = sale.quantity
        allocated = Decimal(0)
        slices = []
        for lot in candidates:
            take = min(remaining, Decimal(lot['quantity']))
            remaining -= take
            # Round cumulative fees rather than each slice individually. A dust
            # lot may have gross proceeds smaller than one fee rounding unit.
            cumulative = sale.fees
            if remaining:
                cumulative = (sale.fees * (sale.quantity - remaining) / sale.quantity).quantize(Decimal('1e-12'))
                cumulative = max(allocated, sale.fees - remaining * sale.unitPrice, cumulative)
                cumulative = min(sale.fees, allocated + take * sale.unitPrice, cumulative)
            slices.append(SaleSlice(lot['id'], take, cumulative - allocated))
            allocated = cumulative
            if not remaining:
                return slices
        raise ValueError('FIFO sale quantity exceeds owned quantity for symbol' if sale.symbol
                         else 'Sale quantity exceeds selected lot')
