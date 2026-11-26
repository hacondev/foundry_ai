"""Quality costs: weights in kilograms, repair rates in PLN per minute."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

REPAIR_MINUTES = (15, 30, 45, 60, 90, 120)
WELDING_MINUTES = REPAIR_MINUTES + (180, 240, 300, 360, 420, 500, 560, 620)
REPAIR_RATES = {
    'szlifowanie': '0.70',
    'szpachlowanie': '0.63',
    'spawanie': '0.60',
}
THREAD_REPAIR_DECISIONS = ('poprawa gwintu', 'naprawa gwintu')
THREAD_REPAIR_UNIT_COST = Decimal('0.25') * Decimal('77.48')
MAX_QUALITY_COST = Decimal('99999999.99')


def calculate_quality_cost(decision, minutes=None, weight_kg=None, *, reduction_count=None):
    decision = decision.strip().lower()
    if decision == 'złomować':
        try:
            weight = Decimal(str(weight_kg))
        except InvalidOperation:
            raise ValueError('Brak poprawnej wagi żeliwa produktu.') from None
        if not weight.is_finite() or weight <= 0:
            raise ValueError('Waga żeliwa produktu musi być większa od zera.')
        cost = Decimal('5045') * weight / Decimal('1000')
    elif decision in THREAD_REPAIR_DECISIONS:
        digits = str(reduction_count).strip().lstrip('0')
        if not digits.isascii() or not digits.isdecimal():
            raise ValueError('Podaj liczbę redukcji jako dodatnią liczbę całkowitą.')
        max_count = int(MAX_QUALITY_COST // THREAD_REPAIR_UNIT_COST)
        if len(digits) > len(str(max_count)) or int(digits) > max_count:
            raise ValueError('Koszt przekracza dopuszczalny zakres kwoty.')
        cost = int(digits) * THREAD_REPAIR_UNIT_COST
    elif decision in REPAIR_RATES:
        allowed = WELDING_MINUTES if decision == 'spawanie' else REPAIR_MINUTES
        if str(minutes) not in {str(value) for value in allowed}:
            raise ValueError('Wybierz prawidłowy czas naprawy z listy.')
        cost = Decimal(str(minutes)) * Decimal(REPAIR_RATES[decision])
    else:
        cost = Decimal('0')
    cost = cost.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    if cost > MAX_QUALITY_COST:
        raise ValueError('Koszt przekracza dopuszczalny zakres kwoty.')
    return cost
