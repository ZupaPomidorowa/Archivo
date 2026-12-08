"""Generate the demo documents used for manual demos and tests.

    uv run --locked python tests/make_demo_files.py            # writes ./demo-files/

Produces PDFs that already contain a text layer (OCR should be skipped), scanned-looking images
(one rotated, for orientation correction), a German document for language detection, a folder for
folder upload, and an exact duplicate. Everything is synthetic; no real personal data.
"""

import sys
from pathlib import Path

# Run as a script, so make the project root importable for the shared generators.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.demo_data import scan_image, text_pdf  # noqa: E402

DOCUMENTS = {
    "Car insurance renewal 2026.pdf": text_pdf(
        [
            [
                "NORDWAVE INSURANCE                          Policy no. KR-55120",
                "Warszawa, 14 January 2026",
                "",
                "Renewal of your comprehensive car insurance",
                "",
                "Dear Ms Kowalska,",
                "Your policy for the vehicle Skoda Octavia, registration WX 4821K,",
                "will be renewed on 1 February 2026 for a further twelve months.",
            ],
            [
                "The annual premium for comprehensive car insurance is 1,842.00 PLN,",
                "payable in four instalments of 460.50 PLN.",
                "The first instalment is due on 1 February 2026.",
            ],
            ["Your no-claims discount remains at 40%.", "", "Yours sincerely,", "Customer Service"],
        ]
    ),
    "Bank statement March 2026.pdf": text_pdf(
        [
            [
                "BANK STATEMENT  01.03.2026 - 31.03.2026",
                "",
                "05.03  SALARY ACME SP. Z O.O.            +8,450.00 PLN",
                "12.03  GROCERIES                           -312.40 PLN",
                "31.03  DIRECT DEBIT NORDWAVE CAR INSURANCE -460.50 PLN",
            ]
        ]
    ),
    "Rechnung Stadtwerke Januar 2026.pdf": text_pdf(
        [
            [
                "Stadtwerke Graz - Rechnung Nr. 2026-0117",
                "Rechnungsdatum: 20. Januar 2026",
                "",
                "Stromverbrauch Dezember 2025: 312 kWh",
                "Gesamtbetrag: 96,40 EUR",
                "Fällig am 5. Februar 2026. Vielen Dank für Ihre Zahlung.",
            ]
        ]
    ),
    "pharmacy receipt.jpg": scan_image(
        "PHARMACY RECEIPT",
        [
            "Apteka Centrum, ul. Dluga 5, Krakow",
            "Date: 03 Nov 2026",
            "",
            "Ibuprofen 200 mg x2          18.40 PLN",
            "Vitamin D3 2000 IU           24.99 PLN",
            "",
            "TOTAL                        43.39 PLN",
        ],
        rotate=90,
        fmt="JPEG",
    ),
    "lease agreement scan.png": scan_image(
        "UMOWA NAJMU LOKALU",
        [
            "Lease agreement / Umowa najmu",
            "Address: ul. Prosta 12/4, Warszawa",
            "Start: 1 March 2026     End: 28 February 2027",
            "Monthly rent: 3,200.00 PLN",
            "Deposit: 6,400.00 PLN",
        ],
    ),
}

FOLDER = {
    "Taxes 2026/PIT-37 tax return 2026.pdf": text_pdf(
        [["PIT-37 annual tax return 2026", "Total income: 101,400.00 PLN", "Tax due: 9,120.00 PLN"]]
    ),
    "Taxes 2026/receipts/donation receipt.pdf": text_pdf(
        [["Donation receipt", "Polish Red Cross", "Amount: 250.00 PLN", "Date: 12 June 2026"]]
    ),
}


def main(target: Path):
    target.mkdir(parents=True, exist_ok=True)
    for name, content in {**DOCUMENTS, **FOLDER}.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    duplicates = target / "duplicates"
    duplicates.mkdir(exist_ok=True)
    (duplicates / "Car insurance renewal 2026 (copy).pdf").write_bytes(
        DOCUMENTS["Car insurance renewal 2026.pdf"]
    )
    for path in sorted(target.rglob("*")):
        if path.is_file():
            print(path.relative_to(target), f"{path.stat().st_size:,} bytes")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else Path("demo-files"))
