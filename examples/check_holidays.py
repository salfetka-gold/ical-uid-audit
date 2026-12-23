"""Optional integration check. Install ical-uid-audit and a holidays checkout first."""

from holidays import country_holidays, financial_holidays
from holidays.ical import ICalExporter

from ical_uid_audit import audit, parse, render


def events(calendar):
    return parse(ICalExporter(calendar).generate(return_bytes=True))


def main():
    us = country_holidays("US", years=2026)
    nyse = financial_holidays("NYSE", years=2026)
    mixed = events(us + nyse)
    separate = audit("disjoint", [events(us), mixed])
    reordered = audit("stable", [mixed, events(nyse + us)])
    print(render(separate))
    print(render(reordered))
    return int(bool(separate["issues"] or reordered["issues"]))


if __name__ == "__main__":
    raise SystemExit(main())
