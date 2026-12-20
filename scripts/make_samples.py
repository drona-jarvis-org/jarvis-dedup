#!/usr/bin/env python3
"""Write demo files into input/ that exercise all three duplicate tiers.

    python scripts/make_samples.py [input_dir]

Produces:
    invoice_original.txt  base document
    invoice_copy.txt      byte-identical copy            -> T0
    invoice_reflow.txt    same words, different layout   -> T1
    invoice_v2.txt        one value changed (~0.98)      -> T2
    invoice_v3.txt        heavily rewritten (~0.6)       -> not a duplicate
    notes.txt             unrelated

Drop your own images/PDFs next to these to exercise the OCR path.
"""

from __future__ import annotations

import sys
from pathlib import Path


def invoice(changed_line: int | None = None, rewrite: bool = False) -> str:
    head = (
        "ACME Corporation Invoice INV-4471 dated 12 March 2026.\n"
        "Bill to: Globex Industries, 221 Harbour Road, Singapore 049315.\n"
        "Payment terms net 30. Remit to account 8891-2210.\n"
    )
    lines = []
    for i in range(60):
        if rewrite and i % 2 == 0:
            lines.append(
                f"Item {i:03d} covers the managed service bundle at level {i} "
                f"billed monthly at {100 + i} dollars excluding duties."
            )
            continue
        quantity = 2 if i == changed_line else 1
        lines.append(
            f"Line {i:03d}: platform subscription tier {i}, "
            f"quantity {quantity}, unit price {100 + i}.00 USD, tax 18 percent."
        )
    return head + "\n".join(lines) + "\nTotal due 72000.00 USD. Thank you for your business.\n"


def main() -> int:
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("input")
    target.mkdir(parents=True, exist_ok=True)

    base = invoice()
    files = {
        "invoice_original.txt": base,
        "invoice_copy.txt": base,
        "invoice_reflow.txt": base.upper().replace(" ", "\n").replace(".", " . "),
        "invoice_v2.txt": invoice(changed_line=17),
        "invoice_v3.txt": invoice(rewrite=True),
        "notes.txt": " ".join(f"lorem{i} ipsum{i} dolor{i}" for i in range(200)) + "\n",
    }
    for name, text in files.items():
        (target / name).write_text(text, encoding="utf-8")
        print(f"wrote {target / name}")
    print("\nNow run:  jarvis-dedup run")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
