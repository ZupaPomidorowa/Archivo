"""Synthetic demo archive: realistic folders and documents for a test account.

Used by ``python -m app.cli seed-demo --email you@example.com`` and ``tests/make_demo_files.py``.
Everything is invented; no real personal data. Page text is the text written into each file, and
jobs are labelled ``development_fake`` because no OCR runs.
"""

import io
from dataclasses import dataclass, field
from datetime import date

from PIL import Image, ImageDraw, ImageFilter, ImageFont


def text_pdf(pages: list[list[str]]) -> bytes:
    """A small PDF with a Helvetica text layer (WinAnsi, so German umlauts work)."""
    objects: list[bytes] = []

    def add(body: bytes) -> int:
        objects.append(body)
        return len(objects)

    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    pages_id = len(objects) + 1 + 2 * len(pages)
    page_ids = []
    for lines in pages:
        stream = ["BT /F1 12 Tf 72 770 Td 17 TL"]
        for index, line in enumerate(lines):
            safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            stream.append(f"({safe}) {'Tj' if index == 0 else chr(39)}")
        stream.append("ET")
        data = "\n".join(stream).encode("cp1252", errors="replace")
        content = add(b"<< /Length %d >>\nstream\n" % len(data) + data + b"\nendstream")
        page_ids.append(
            add(
                b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 595 842] "
                b"/Resources << /Font << /F1 %d 0 R >> >> /Contents %d 0 R >>"
                % (pages_id, font, content)
            )
        )
    kids = b" ".join(b"%d 0 R" % page for page in page_ids)
    add(b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids, len(page_ids)))
    catalog = add(b"<< /Type /Catalog /Pages %d 0 R >>" % pages_id)
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n" % number + body + b"\nendobj\n")
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for offset in offsets:
        out.write(b"%010d 00000 n \n" % offset)
    out.write(
        b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n"
        % (len(objects) + 1, catalog, xref)
    )
    return out.getvalue()


def scan_image(title: str, lines: list[str], *, rotate=0, fmt="PNG") -> bytes:
    """A paper-coloured 'scan' with slight blur, optionally rotated as a phone photo would be."""
    image = Image.new("RGB", (1240, 1754), (250, 247, 238))
    draw = ImageDraw.Draw(image)
    heading = ImageFont.load_default(size=46)
    body = ImageFont.load_default(size=30)
    draw.text((110, 120), title, font=heading, fill=(25, 25, 25))
    draw.line((110, 190, 1130, 190), fill=(40, 40, 40), width=3)
    for index, line in enumerate(lines):
        draw.text((110, 250 + index * 52), line, font=body, fill=(40, 40, 40))
    image = image.filter(ImageFilter.GaussianBlur(0.6))
    if rotate:
        image = image.rotate(rotate, expand=True, fillcolor=(210, 210, 205))
    out = io.BytesIO()
    image.save(out, format=fmt, **({"quality": 88} if fmt == "JPEG" else {}))
    return out.getvalue()


# Archive layout (folder path -> palette color), matching the Documents page mock. Parents are
# listed before their subfolders.
FOLDERS = {
    "Car": "blue",
    "Car/Insurance": "blue",
    "Car/Service & repairs": "slate",
    "Home & lease": "amber",
    "Home & lease/Utilities": "amber",
    "Home & lease/Warranties": "teal",
    "Finance": "teal",
    "Finance/Bank statements": "teal",
    "Finance/Payslips": "olive",
    "Medical": "terracotta",
    "Taxes 2026": "plum",
    "Inbox": "slate",
}


@dataclass(frozen=True)
class DemoDocument:
    filename: str
    title: str
    document_type: str
    document_date: date
    pages: list[list[str]]
    folder: str | None = None
    tags: list[str] = field(default_factory=list)
    senders: list[str] = field(default_factory=list)
    amounts: list[tuple[str, str]] = field(default_factory=list)
    image: bool = False  # Render the first page as a scanned image instead of a PDF.
    rotate: int = 0
    trashed: bool = False

    def content(self) -> tuple[bytes, str]:
        if self.image:
            lines = self.pages[0]
            fmt = "JPEG" if self.filename.lower().endswith((".jpg", ".jpeg")) else "PNG"
            data = scan_image(lines[0].upper(), lines[1:], rotate=self.rotate, fmt=fmt)
            return data, "image/jpeg" if fmt == "JPEG" else "image/png"
        return text_pdf(self.pages), "application/pdf"


DOCUMENTS = [
    DemoDocument(
        "Car insurance renewal 2026.pdf",
        "Car insurance renewal 2026",
        "Insurance policy",
        date(2026, 1, 14),
        [
            [
                "NORDWAVE INSURANCE                          Policy no. KR-55120",
                "Warszawa, 14 January 2026",
                "Renewal of your comprehensive car insurance",
                "Dear Ms Kowalska,",
                "Your policy for the vehicle Skoda Octavia, registration WX 4821K,",
                "will be renewed on 1 February 2026 for a further twelve months.",
            ],
            [
                "The annual premium for comprehensive car insurance is 1,842.00 PLN,",
                "payable in four instalments of 460.50 PLN.",
                "The first instalment is due on 1 February 2026.",
            ],
            ["Your no-claims discount remains at 40%.", "Yours sincerely,", "Customer Service"],
        ],
        folder="Car/Insurance",
        tags=["insurance", "car"],
        senders=["Nordwave Insurance"],
        amounts=[("1842.00", "PLN")],
    ),
    DemoDocument(
        "Damage claim rear bumper.pdf",
        "Damage claim — rear bumper",
        "Claim form",
        date(2025, 8, 21),
        [
            ["DAMAGE CLAIM FORM", "Policy KR-55120", "Date of incident: 19 August 2025"],
            [
                "Incident reported under the car insurance policy KR-55120.",
                "Rear bumper dented in a car park.",
            ],
            ["Estimated repair cost: 2,150.00 PLN", "Workshop: AutoSerwis Mokotow"],
            ["Signature of the policyholder", "Anna Kowalska"],
        ],
        folder="Car/Insurance",
        tags=["claim", "car", "insurance"],
        senders=["Nordwave Insurance"],
        amounts=[("2150.00", "PLN")],
    ),
    DemoDocument(
        "Oil change and inspection.pdf",
        "Oil change and inspection",
        "Invoice",
        date(2025, 7, 2),
        [
            [
                "AutoSerwis Mokotow - Invoice FV/2025/07/112",
                "Oil change, filters, inspection",
                "Total: 689.00 PLN",
            ]
        ],
        folder="Car/Service & repairs",
        tags=["car", "service"],
        senders=["AutoSerwis Mokotow"],
        amounts=[("689.00", "PLN")],
    ),
    DemoDocument(
        "Lease agreement 2026.pdf",
        "Lease agreement 2026",
        "Contract",
        date(2026, 2, 20),
        [
            ["UMOWA NAJMU LOKALU / LEASE AGREEMENT", "Address: ul. Prosta 12/4, Warszawa"],
            ["Start: 1 March 2026     End: 28 February 2027", "Monthly rent: 3,200.00 PLN"],
            ["Deposit: 6,400.00 PLN", "Utilities are paid separately by the tenant."],
        ],
        folder="Home & lease",
        tags=["lease", "home"],
        senders=["Jan Nowak (landlord)"],
        amounts=[("3200.00", "PLN"), ("6400.00", "PLN")],
    ),
    DemoDocument(
        "Electricity bill October 2026.pdf",
        "Electricity bill — October 2026",
        "Invoice",
        date(2026, 10, 30),
        [
            [
                "ENERGA OBROT - Invoice for electricity",
                "Period: October 2026, 214 kWh",
                "Amount due: 187.45 PLN by 14 November 2026",
            ]
        ],
        folder="Home & lease/Utilities",
        tags=["utilities", "home"],
        senders=["Energa Obrot"],
        amounts=[("187.45", "PLN")],
    ),
    DemoDocument(
        "Dishwasher warranty card.jpg",
        "Dishwasher warranty card",
        "Warranty",
        date(2026, 10, 3),
        [
            [
                "Warranty card",
                "Bosch Serie 4 dishwasher",
                "Purchased 3 October 2026",
                "Warranty: 24 months",
                "Serial no. SMS4HTI45E-0193",
            ]
        ],
        folder="Home & lease/Warranties",
        tags=["warranty", "home"],
        senders=["Bosch"],
        image=True,
    ),
    DemoDocument(
        "Bank statement March 2026.pdf",
        "Bank statement — March 2026",
        "Bank statement",
        date(2026, 3, 31),
        [
            ["BANK STATEMENT  01.03.2026 - 31.03.2026", "Account 12 1020 1234 0000 5678 9012 3456"],
            [
                "05.03  SALARY ACME SP. Z O.O.            +8,450.00 PLN",
                "12.03  GROCERIES                           -312.40 PLN",
            ],
            ["31.03  DIRECT DEBIT NORDWAVE CAR INSURANCE -460.50 PLN"],
            ["Closing balance: 14,208.77 PLN"],
        ],
        folder="Finance/Bank statements",
        tags=["bank"],
        senders=["PKO Bank Polski"],
        amounts=[("460.50", "PLN")],
    ),
    DemoDocument(
        "Payslip October 2026.pdf",
        "Payslip — October 2026",
        "Payslip",
        date(2026, 10, 31),
        [
            [
                "ACME Sp. z o.o. - Payslip October 2026",
                "Gross salary: 11,500.00 PLN",
                "Net salary: 8,450.00 PLN",
            ],
            ["Paid on 5 November 2026"],
        ],
        folder="Finance/Payslips",
        tags=["salary"],
        senders=["ACME Sp. z o.o."],
        amounts=[("8450.00", "PLN")],
    ),
    DemoDocument(
        "Dentist invoice 11-2026.pdf",
        "Dentist invoice 11-2026",
        "Invoice",
        date(2026, 11, 20),
        [
            [
                "Dental Clinic Usmiech - Invoice 2026/11/0457",
                "Filling, tooth 26",
                "Total: 350.00 PLN, paid by card",
            ]
        ],
        folder="Medical",
        tags=["medical", "tax"],
        senders=["Dental Clinic Usmiech"],
        amounts=[("350.00", "PLN")],
    ),
    DemoDocument(
        "Blood test results.pdf",
        "Blood test results",
        "Medical",
        date(2025, 12, 9),
        [
            [
                "DIAGNOSTYKA LAB - Results",
                "Sample taken 9 December 2025",
                "Haemoglobin 13.8 g/dL (normal)",
            ],
            ["Cholesterol 182 mg/dL (normal)"],
        ],
        folder="Medical",
        tags=["medical"],
        senders=["Diagnostyka"],
    ),
    DemoDocument(
        "PIT-37 tax return 2025.pdf",
        "PIT-37 tax return 2025",
        "Tax form",
        date(2026, 4, 28),
        [
            ["PIT-37 annual tax return for 2025", "Taxpayer: Anna Kowalska"],
            ["Total income: 138,000.00 PLN"],
            ["Tax due: 12,420.00 PLN", "Refund: 640.00 PLN"],
        ],
        folder="Taxes 2026",
        tags=["tax"],
        senders=["Urzad Skarbowy Warszawa"],
        amounts=[("640.00", "PLN")],
    ),
    DemoDocument(
        "Schreiben der Versicherung.pdf",
        "Schreiben der Versicherung",
        "Letter",
        date(2025, 5, 5),
        [
            [
                "Allianz Versicherung - Ihre Hausratversicherung",
                "Sehr geehrte Frau Kowalska,",
                "Ihr Beitrag für 2025 beträgt 96,40 EUR.",
                "Fällig am 1. Juni 2025.",
            ]
        ],
        folder="Inbox",
        tags=["insurance"],
        senders=["Allianz Versicherung"],
        amounts=[("96.40", "EUR")],
    ),
    DemoDocument(
        "Hardware store receipt.jpg",
        "Hardware store receipt",
        "Receipt",
        date(2026, 11, 16),
        [
            [
                "Receipt",
                "Leroy Merlin Warszawa",
                "16 Nov 2026",
                "Wall paint 5 L      139.00 PLN",
                "Brushes x3          27.50 PLN",
                "TOTAL               166.50 PLN",
            ]
        ],
        tags=["receipt"],
        senders=["Leroy Merlin"],
        amounts=[("166.50", "PLN")],
        image=True,
        rotate=90,
    ),
    DemoDocument(
        "Passport copy.pdf",
        "Passport copy",
        "ID document",
        date(2026, 9, 2),
        [
            ["PASSPORT COPY - Republic of Poland", "Surname: KOWALSKA  Given names: ANNA"],
            ["Valid until: 14 March 2034"],
        ],
        tags=["id"],
    ),
    DemoDocument(
        "Gym membership card.png",
        "Gym membership card",
        "Card",
        date(2026, 3, 14),
        [
            [
                "Gym membership",
                "CityFit Mokotow",
                "Member: Anna Kowalska",
                "Valid until 14 March 2027",
            ]
        ],
        image=True,
    ),
    DemoDocument(
        "Old electricity tariff 2023.pdf",
        "Old electricity tariff 2023",
        "Contract",
        date(2023, 1, 1),
        [["Electricity tariff G11 - 2023", "Price per kWh: 0.79 PLN"]],
        folder="Home & lease/Utilities",
        tags=["utilities"],
        trashed=True,
    ),
]
