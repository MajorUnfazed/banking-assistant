"""Generate 7 multi-page synthetic PDF brochures/handbooks in data/corpus/.

Covers Retail FAQ, SBI-inspired Customer Segments (Retail, Corporate Salary, Wealth/Premier,
Senior Citizen, NRI), Debit Card Tiers (Classic/Gold/Platinum), Gold Rewards Credit Card,
Senior Citizen Special FD Scheme, NRI Banking Guide (NRE/NRO/FCNR), and Education/Gold Loans.
Each PDF includes running headers/footers to verify extraction-artifact cleaning and real
1-indexed page preservation in rag/ingest.py.
"""

from pathlib import Path

from shared.config import PROJECT_ROOT

_TYPOGRAPHIC_TRANSLATION = str.maketrans(
    {
        "\u2014": " - ",
        "\u2013": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
    }
)


def _escape_pdf_text(text: str) -> str:
    normalized = text.translate(_TYPOGRAPHIC_TRANSLATION)
    return normalized.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def build_minimal_pdf(pages: list[list[str]], metadata: dict[str, str]) -> bytes:
    """Build a standards-compliant PDF 1.4 document using Type1 Helvetica font."""
    objects: list[bytes] = []

    def add_obj(data: bytes) -> int:
        objects.append(data)
        return len(objects)

    font_id = add_obj(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")

    content_ids: list[int] = []
    for page_lines in pages:
        stream_cmds = ["BT", "/F1 10.5 Tf", "48 762 Td", "14.5 TL"]
        for idx, line in enumerate(page_lines):
            escaped = _escape_pdf_text(line)
            if idx == 0:
                stream_cmds.append(f"({escaped}) Tj")
            else:
                stream_cmds.append(f"T* ({escaped}) Tj")
        stream_cmds.append("ET")
        stream_bytes = "\n".join(stream_cmds).encode("latin-1", errors="replace")
        content_obj = (
            f"<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream"
        )
        content_ids.append(add_obj(content_obj))

    pages_tree_placeholder_idx = len(objects)
    pages_tree_id = add_obj(b"")

    page_ids: list[int] = []
    for cid in content_ids:
        page_dict = (
            f"<< /Type /Page /Parent {pages_tree_id} 0 R "
            f"/MediaBox [0 0 612 792] "
            f"/Resources << /Font << /F1 {font_id} 0 R >> >> "
            f"/Contents {cid} 0 R >>"
        ).encode("ascii")
        page_ids.append(add_obj(page_dict))

    kids_str = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects[pages_tree_placeholder_idx] = (
        f"<< /Type /Pages /Kids [{kids_str}] /Count {len(page_ids)} >>".encode("ascii")
    )

    catalog_id = add_obj(f"<< /Type /Catalog /Pages {pages_tree_id} 0 R >>".encode("ascii"))

    info_entries = " ".join(f"/{k} ({_escape_pdf_text(v)})" for k, v in metadata.items())
    info_id = add_obj(f"<< {info_entries} >>".encode("latin-1", errors="replace"))

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = [0]
    for idx, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out.extend(f"{idx} 0 obj\n".encode("ascii"))
        out.extend(obj)
        out.extend(b"\nendobj\n")

    xref_pos = len(out)
    out.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))

    trailer = (
        f"trailer\n<< /Size {len(objects) + 1} /Root {catalog_id} 0 R /Info {info_id} 0 R >>\n"
        f"startxref\n{xref_pos}\n%%EOF\n"
    ).encode("ascii")
    out.extend(trailer)
    return bytes(out)


def _write_brochure(
    corpus_dir: Path,
    filename: str,
    title: str,
    subject_fields: dict[str, str],
    pages: list[list[str]],
) -> Path:
    subject = ";".join(f"{k}={v}" for k, v in subject_fields.items())
    meta = {
        "Title": title,
        "Author": "Horizon Sandbox Bank",
        "Subject": subject,
    }
    target = corpus_dir / filename
    target.write_bytes(build_minimal_pdf(pages, meta))
    return target


def generate_all_sample_pdfs(corpus_dir: Path | None = None) -> list[Path]:
    target_dir = corpus_dir or (PROJECT_ROOT / "data" / "corpus")
    target_dir.mkdir(parents=True, exist_ok=True)
    generated: list[Path] = []

    # 1. Retail Banking FAQ Brochure (3 pages)
    generated.append(
        _write_brochure(
            target_dir,
            "faq_retail_banking_brochure.pdf",
            "Horizon Sandbox Bank Retail Banking FAQ Brochure",
            {
                "document_id": "FAQ-RETAIL-001",
                "version": "1.1",
                "effective_date": "2026-06-15",
                "validity_status": "ACTIVE",
                "product_name": "Retail Banking FAQ Brochure",
                "product_category": "policy",
                "segment": "All",
            },
            [
                [
                    "HORIZON SANDBOX BANK - OFFICIAL PUBLIC BROCHURE",
                    "Section: Account Opening and KYC Frequently Asked Questions",
                    "Q: What documents are required to open a retail bank account at Horizon Sandbox Bank?",
                    "A: Applicants aged 18 or older need a valid government-issued photo ID (passport,",
                    "national ID, or driver license) and proof of residential address dated within 90 days.",
                    "Q: How long does digital onboarding and KYC verification take?",
                    "A: Standard online KYC verification completes within 1 business day; complex reviews",
                    "requiring manual document verification take up to 3 business days.",
                    "Q: Can non-residents open a Horizon Everyday Savings or Current Account?",
                    "A: Standard retail accounts require local residency; Non-Resident Indians and expats",
                    "should open a dedicated Horizon NRI (NRE/NRO) account with passport and overseas proof.",
                    "Horizon Sandbox Bank | Synthetic Educational Brochure | Page 1 of 3",
                ],
                [
                    "HORIZON SANDBOX BANK - OFFICIAL PUBLIC BROCHURE",
                    "Section: Card Security, Lost Cards and Travel Notifications FAQ",
                    "Q: What should I do immediately if my debit or credit card is lost or stolen?",
                    "A: Freeze the card immediately inside the Horizon mobile app or call 24/7 Lost Card",
                    "Support at 1-800-555-0199 (synthetic sandbox hotline). Standard replacement cards",
                    "are issued at $0.00 fee and arrive in 5 to 7 business days; expedited 2-day courier",
                    "replacement costs $25.00 ($0.00 for Premier and Platinum cardholders).",
                    "Q: Do I need to set a travel notice before using my card abroad?",
                    "A: Travel notices are optional because EMV chip and real-time fraud monitoring run",
                    "automatically, though adding travel dates in mobile banking reduces false declines.",
                    "Horizon Sandbox Bank | Synthetic Educational Brochure | Page 2 of 3",
                ],
                [
                    "HORIZON SANDBOX BANK - OFFICIAL PUBLIC BROCHURE",
                    "Section: Account Closure, Dormancy and Statement Requests FAQ",
                    "Q: When is a Horizon Sandbox Bank account classified as dormant or inactive?",
                    "A: Accounts with no customer-initiated transactions for 24 consecutive months are",
                    "flagged as dormant to protect against unauthorized access. No dormancy fee is charged.",
                    "Q: How do I reactivate a dormant account or request archival paper statements?",
                    "A: Reactivation requires photo ID verification at any Horizon branch or verified video",
                    "KYC session. Digital PDF statements are free for the past 7 years; mailed archival",
                    "paper copies older than 12 months incur a $5.00 per-statement retrieval fee.",
                    "Horizon Sandbox Bank | Synthetic Educational Brochure | Page 3 of 3",
                ],
            ],
        )
    )

    # 2. SBI-Inspired Customer Segments & Relationship Tiers Handbook (3 pages)
    generated.append(
        _write_brochure(
            target_dir,
            "seg_customer_tiers_handbook.pdf",
            "Horizon Sandbox Bank Customer Segments & Relationship Tiers Handbook",
            {
                "document_id": "POL-SEG-001",
                "version": "2.0",
                "effective_date": "2026-07-01",
                "validity_status": "ACTIVE",
                "product_name": "Customer Segments & Relationship Tiers Handbook",
                "product_category": "policy",
                "segment": "All",
            },
            [
                [
                    "HORIZON SANDBOX BANK - OFFICIAL PUBLIC BROCHURE",
                    "Section: Standard Retail and Corporate Salary Package Benefits",
                    "Horizon Sandbox Bank structures relationship benefits across five customer segments",
                    "(modeled after multi-tier public retail banking programs):",
                    "1. Standard Retail Segment: Standard $500 Savings MAB, $1,000/day ATM withdrawal limit,",
                    "$20 domestic / $40 international wire fee, eligible for Classic Debit and Cashback Credit.",
                    "2. Corporate Salary Package Segment (Silver / Gold / Diamond / Platinum salary bands):",
                    "- Zero Minimum Average Balance ($0.00 MAB) on salary-linked accounts permanently.",
                    "- Free unlimited ATM withdrawals at Horizon ATMs plus 5 free out-of-network ATM uses/month.",
                    "- Complimentary Gold International Debit Card with $0 annual issuance fee.",
                    "- 50% concession on Personal Loan and Auto Loan processing fees (subject to underwriting).",
                    "- Complimentary personal accident insurance cover up to $25,000 while salary credits active.",
                    "- Free domestic incoming/outgoing wire transfers up to 2 wires per calendar month.",
                    "Horizon Sandbox Bank | Synthetic Educational Brochure | Page 1 of 3",
                ],
                [
                    "HORIZON SANDBOX BANK - OFFICIAL PUBLIC BROCHURE",
                    "Section: Wealth and Premier Banking Tier Privileges",
                    "3. Wealth / Premier Segment (Minimum $50,000 combined Total Relationship Value or",
                    "$150,000+ verified annual income):",
                    "- Dedicated Relationship Manager and priority branch lounge service.",
                    "- $0.00 Monthly Average Balance fees across Savings and Current accounts.",
                    "- $0.00 domestic wire fees and up to 5 free international SWIFT wires per month.",
                    "- Complimentary Platinum International Debit Card ($0 annual fee, 0% foreign markup).",
                    "- Annual fee waiver ($0.00) on Horizon Premier Rewards Credit Card with $50,000+ deposits.",
                    "- Up to 25% annual concession on standard safe-deposit locker rental fees.",
                    "- Preferential +0.15% indicative bonus APY on 12m+ Fixed Deposits and 0% loan processing fee.",
                    "Horizon Sandbox Bank | Synthetic Educational Brochure | Page 2 of 3",
                ],
                [
                    "HORIZON SANDBOX BANK - OFFICIAL PUBLIC BROCHURE",
                    "Section: Senior Citizen and NRI Customer Segment Benefits",
                    "4. Senior Citizen Segment (Resident individuals aged 60 years and older):",
                    "- Additional +0.50% indicative interest rate on all Fixed Deposit tenures (up to +0.75%",
                    "  on the 5-year Horizon Senior Care Special FD tenure; indicative and non-guaranteed).",
                    "- Zero monthly maintenance fee ($0.00) on Everyday Savings with reduced $100 MAB.",
                    "- Complimentary Gold Debit Card, free paper checkbooks, and priority branch queues.",
                    "- Doorstep banking pickup/delivery for KYC, life-certificate verification, and check deposits",
                    "  up to 3 free doorstep visits per month.",
                    "5. NRI (Non-Resident) Segment: Access to NRE, NRO, and FCNR multi-currency accounts,",
                    "dedicated international remittance desk, complimentary Platinum Debit Card on Premier NRI",
                    "balances ($25,000+), and $0.00 incoming international SWIFT wire fees.",
                    "Horizon Sandbox Bank | Synthetic Educational Brochure | Page 3 of 3",
                ],
            ],
        )
    )

    # 3. Debit Card Tiers Brochure: Classic vs Gold vs Platinum (3 pages)
    generated.append(
        _write_brochure(
            target_dir,
            "card_debit_tiers_brochure.pdf",
            "Horizon Sandbox Bank Debit Card Tiers - Classic, Gold & Platinum Comparison",
            {
                "document_id": "PROD-CARD-TIERS-001",
                "version": "2.0",
                "effective_date": "2026-07-01",
                "validity_status": "ACTIVE",
                "product_name": "Horizon Debit Card Tiers (Classic, Gold, Platinum)",
                "product_category": "cards",
                "segment": "All",
            },
            [
                [
                    "HORIZON SANDBOX BANK - OFFICIAL PUBLIC BROCHURE",
                    "Section: Classic Debit Card Tier Features and Limits",
                    "Horizon Classic Debit Card (Entry Retail Tier):",
                    "- Eligibility: All Standard Retail Savings and Current account holders (age 18+).",
                    "- Annual Maintenance Fee: $0.00 first year ($10.00/year renewal; waived with $500 MAB).",
                    "- Daily ATM Cash Withdrawal Limit: $1,000.00 per day.",
                    "- Daily POS / E-Commerce Spend Limit: $3,000.00 per day.",
                    "- Foreign Transaction Markup: 2.5% on international merchant spend.",
                    "- Airport Lounge Access: Not included.",
                    "- Rewards: 0 points on debit spend. Includes EMV chip and Zero-Liability fraud protection.",
                    "Horizon Sandbox Bank | Synthetic Educational Brochure | Page 1 of 3",
                ],
                [
                    "HORIZON SANDBOX BANK - OFFICIAL PUBLIC BROCHURE",
                    "Section: Gold International Debit Card Tier Benefits and Limits",
                    "Horizon Gold International Debit Card (Mid-Tier - Salary, Senior Citizen & $5,000+ Retail):",
                    "- Eligibility: Corporate Salary, Senior Citizen, or Retail customers with $5,000+ balance.",
                    "- Annual Maintenance Fee: $20.00/year ($0.00 waived for Corporate Salary & Senior Citizens).",
                    "- Daily ATM Cash Withdrawal Limit: $2,000.00 per day (double Classic limit).",
                    "- Daily POS / E-Commerce Spend Limit: $5,000.00 per day.",
                    "- Foreign Transaction Markup: 1.5% on international spend (reduced from Classic 2.5%).",
                    "- Complimentary Airport Lounge Access: 2 complimentary domestic airport lounge visits per",
                    "  calendar quarter (8 visits per year) on presenting the Gold Debit Card.",
                    "- Rewards & Insurance: Earn 1 reward point per $2 spent on POS/online dining and retail;",
                    "  complimentary $10,000 personal accident cover and 90-day purchase protection up to $1,500.",
                    "Horizon Sandbox Bank | Synthetic Educational Brochure | Page 2 of 3",
                ],
                [
                    "HORIZON SANDBOX BANK - OFFICIAL PUBLIC BROCHURE",
                    "Section: Platinum International Debit Card Tier Benefits and Limits",
                    "Horizon Platinum International Debit Card (Affluent - Wealth/Premier & NRI Premier):",
                    "- Eligibility: Wealth/Premier, Senior Premier, Diamond/Platinum Salary, or NRI ($25,000+).",
                    "- Annual Maintenance Fee: $50.00/year ($0.00 waived for Wealth/Premier and NRI Premier).",
                    "- Daily ATM Cash Withdrawal Limit: $3,500.00 per day.",
                    "- Daily POS / E-Commerce Spend Limit: $10,000.00 per day.",
                    "- Foreign Transaction Markup: 0.0% foreign transaction markup worldwide.",
                    "- Complimentary Airport Lounge Access: 4 domestic + 2 international airport lounge visits",
                    "  per calendar quarter (24 total complimentary visits per year).",
                    "- Rewards & Insurance: Earn 2 reward points per $1 on international and dining spend;",
                    "  complimentary $50,000 personal accident cover, $100,000 air accident cover, and free",
                    "  expedited 2-day global emergency card replacement.",
                    "Horizon Sandbox Bank | Synthetic Educational Brochure | Page 3 of 3",
                ],
            ],
        )
    )

    # 4. Gold Rewards Credit Card Brochure (2 pages)
    generated.append(
        _write_brochure(
            target_dir,
            "card_gold_rewards_brochure.pdf",
            "Horizon Gold Rewards Credit Card Brochure",
            {
                "document_id": "PROD-CARD-GLD-001",
                "version": "1.5",
                "effective_date": "2026-07-15",
                "validity_status": "ACTIVE",
                "product_name": "Horizon Gold Rewards Credit Card",
                "product_category": "cards",
                "segment": "Corporate Salary,Retail",
            },
            [
                [
                    "HORIZON SANDBOX BANK - OFFICIAL PUBLIC BROCHURE",
                    "Section: Gold Rewards Credit Card Eligibility, Annual Fee and Waivers",
                    "Horizon Gold Rewards Credit Card sits between Everyday Cashback ($0 fee) and Premier",
                    "Rewards ($195 fee), offering elevated dining, fuel, milestone, and lounge privileges:",
                    "- Eligibility: Age 21+, minimum annual gross income $40,000 ($35,000 for Corporate Salary",
                    "  package holders), minimum credit score 690 (subject to credit underwriting).",
                    "- Annual Membership Fee: $49.00 per year.",
                    "- Annual Fee Waiver: Automatically waived ($0.00) when annual card spend reaches $5,000",
                    "  or more in the preceding card anniversary year.",
                    "- Indicative Credit Limit Range: $3,000 to $25,000 (determined by underwriting).",
                    "- Indicative Variable Purchase APR: 18.49% to 25.49% APR (indicative, non-guaranteed).",
                    "Horizon Sandbox Bank | Synthetic Educational Brochure | Page 1 of 2",
                ],
                [
                    "HORIZON SANDBOX BANK - OFFICIAL PUBLIC BROCHURE",
                    "Section: Gold Rewards Credit Card Perks, Lounge Access and Milestone Bonuses",
                    "- Accelerated Rewards: Earn 3x reward points per $1 on dining, departmental stores, and",
                    "  movie/entertainment bookings; 1x point per $1 on all other eligible retail purchases.",
                    "- Airport Lounge Benefit: 4 complimentary domestic airport lounge visits per calendar year",
                    "  (1 visit per quarter).",
                    "- Fuel Surcharge Waiver: 1.0% fuel surcharge waiver on fuel transactions between $15 and",
                    "  $100 (maximum waiver $10.00 per billing cycle).",
                    "- Annual Milestone Bonus: Receive a $50 travel or retail e-voucher upon crossing $8,000",
                    "  in annual retail spend.",
                    "- Foreign Transaction Fee: 1.75% (lower than Everyday Cashback's 3.0% fee).",
                    "- Protection: 25-day interest-free grace period, $0 fraud liability, and $500 lost baggage",
                    "  protection. Late payment fee up to $35.00.",
                    "Horizon Sandbox Bank | Synthetic Educational Brochure | Page 2 of 2",
                ],
            ],
        )
    )

    # 5. Senior Citizen Special Fixed Deposit & Savings Scheme (2 pages)
    generated.append(
        _write_brochure(
            target_dir,
            "prod_senior_citizen_fd_scheme.pdf",
            "Horizon Senior Citizen Special Fixed Deposit & Savings Scheme",
            {
                "document_id": "PROD-ACCT-SNR-001",
                "version": "2.0",
                "effective_date": "2026-08-01",
                "validity_status": "ACTIVE",
                "product_name": "Horizon Senior Citizen Special FD Scheme",
                "product_category": "accounts",
                "segment": "Senior Citizen",
            },
            [
                [
                    "HORIZON SANDBOX BANK - OFFICIAL PUBLIC BROCHURE",
                    "Section: Senior Citizen Special FD Indicative Rates and Eligibility",
                    "Modeled on dedicated senior citizen term deposit programs (such as SBI WeCare):",
                    "- Eligibility: Resident individuals aged 60 years and older at deposit opening.",
                    "- Minimum Deposit: $1,000.00; Monthly Maintenance Fee: $0.00.",
                    "- Senior Citizen Rate Advantage: Earn +0.50% extra indicative APY above standard Fixed",
                    "  Deposit rates on tenures from 6 months to 36 months, and +0.75% extra indicative APY",
                    "  on the special 5-year (60-month) Horizon Senior Care FD:",
                    "  * 6-month Senior FD: 4.90% indicative APY (vs 4.40% standard)",
                    "  * 12-month Senior FD: 5.35% indicative APY (vs 4.85% standard)",
                    "  * 24-month Senior FD: 5.55% indicative APY (vs 5.05% standard)",
                    "  * 36-month Senior FD: 5.65% indicative APY (vs 5.15% standard)",
                    "  * 60-month Senior Care Special FD: 5.90% indicative APY.",
                    "- All rates are indicative as of effective date and locked only upon funding confirmation.",
                    "Horizon Sandbox Bank | Synthetic Educational Brochure | Page 1 of 2",
                ],
                [
                    "HORIZON SANDBOX BANK - OFFICIAL PUBLIC BROCHURE",
                    "Section: Senior Citizen Payout Options, Doorstep Banking and Penalties",
                    "- Flexible Interest Payouts: Choose monthly, quarterly, or cumulative-at-maturity payouts",
                    "  credited directly to a Horizon Savings account for regular retirement income.",
                    "- Reduced Early Withdrawal Penalty: 60 days of simple interest (reduced from standard 90",
                    "  to 180 days penalty) for medical emergency closures with supporting documentation.",
                    "- Senior Citizen Savings Privileges: Zero monthly fee with $100 minimum balance, free Gold",
                    "  International Debit Card ($2,000 ATM limit, 2 lounge visits/quarter), free checkbooks,",
                    "  and up to 3 complimentary doorstep banking visits per month.",
                    "- Tax Documentation: Customers eligible for interest withholding exemptions may submit an",
                    "  annual self-declaration form at the start of each fiscal year.",
                    "Horizon Sandbox Bank | Synthetic Educational Brochure | Page 2 of 2",
                ],
            ],
        )
    )

    # 6. NRI Banking Guide — NRE, NRO & FCNR Accounts (2 pages)
    generated.append(
        _write_brochure(
            target_dir,
            "prod_nri_banking_guide.pdf",
            "Horizon Sandbox Bank NRI Banking Guide - NRE, NRO & FCNR Accounts",
            {
                "document_id": "PROD-ACCT-NRI-001",
                "version": "1.3",
                "effective_date": "2026-06-15",
                "validity_status": "ACTIVE",
                "product_name": "Horizon NRI Banking Accounts (NRE, NRO, FCNR)",
                "product_category": "accounts",
                "segment": "NRI",
            },
            [
                [
                    "HORIZON SANDBOX BANK - OFFICIAL PUBLIC BROCHURE",
                    "Section: NRE and NRO Savings Account Features and Repatriability",
                    "Horizon Sandbox Bank offers specialized Non-Resident (NRI) deposit accounts:",
                    "- Eligibility: Non-Resident citizens and Persons of Origin residing abroad with valid",
                    "  passport, overseas residence visa/work permit, and overseas address proof.",
                    "- Horizon NRE (Non-Resident External) Account:",
                    "  * Funded strictly via overseas inward remittances or foreign currency transfers.",
                    "  * Principal and accrued interest are 100% freely repatriable abroad.",
                    "  * Indicative Savings APY: 3.50% (variable; indicative only, non-guaranteed).",
                    "- Horizon NRO (Non-Resident Ordinary) Account:",
                    "  * Designed to manage domestic income such as rent, dividends, or pension.",
                    "  * Repatriation of balances is capped at USD $1,000,000 per financial year after",
                    "    applicable tax clearance documentation; indicative Savings APY: 3.25%.",
                    "Horizon Sandbox Bank | Synthetic Educational Brochure | Page 1 of 2",
                ],
                [
                    "HORIZON SANDBOX BANK - OFFICIAL PUBLIC BROCHURE",
                    "Section: FCNR Foreign Currency Deposits, NRI Remittances and Card Perks",
                    "- Horizon FCNR (Foreign Currency Non-Resident) Term Deposit:",
                    "  * Hold fixed deposits directly in USD, EUR, or GBP for 12 to 60 months, shielding",
                    "    principal from local currency exchange-rate fluctuations; 100% repatriable.",
                    "  * Minimum deposit: $2,500 USD (or EUR/GBP equivalent); indicative 12m USD APY: 4.95%.",
                    "- Remittance & Wire Fees: $0.00 incoming international SWIFT wire fee for all NRI",
                    "  accounts; outgoing international SWIFT wire is $15.00 ($0.00 for NRI Premier $25,000+).",
                    "- NRI Debit Card Privileges: Eligible for complimentary Platinum International Debit Card",
                    "  (0% foreign markup, $3,500/day ATM limit, 24 lounge visits/yr) when maintaining $25,000+",
                    "  in combined NRI balances.",
                    "Horizon Sandbox Bank | Synthetic Educational Brochure | Page 2 of 2",
                ],
            ],
        )
    )

    # 7. Education Loan & Gold Loan Guide (2 pages)
    generated.append(
        _write_brochure(
            target_dir,
            "prod_education_and_gold_loans.pdf",
            "Horizon Scholar Education Loan & Instant Gold Loan Product Guide",
            {
                "document_id": "PROD-LOAN-EDU-001",
                "version": "1.6",
                "effective_date": "2026-07-01",
                "validity_status": "ACTIVE",
                "product_name": "Horizon Scholar Education Loan & Gold Loan",
                "product_category": "loans",
                "segment": "All",
            },
            [
                [
                    "HORIZON SANDBOX BANK - OFFICIAL PUBLIC BROCHURE",
                    "Section: Horizon Scholar Education Loan Eligibility, Rates and Moratorium",
                    "Modeled on premier university scholar loan schemes for higher education:",
                    "- Loan Amount: $5,000 to $75,000 for domestic degree programs; up to $150,000 for",
                    "  accredited international universities (covers tuition, housing, books, and travel).",
                    "- Collateral Threshold: Zero collateral required up to $20,000 (co-borrower income proof",
                    "  required); tangible collateral required above $20,000.",
                    "- Indicative APR Range: 7.40% to 10.25% APR variable (indicative, non-guaranteed).",
                    "- Concessions: 0.50% indicative APR concession for female student applicants and 0.25%",
                    "  concession for Corporate Salary or Premier banking families.",
                    "- Repayment Moratorium: Course duration plus 12 months (or 6 months after employment,",
                    "  whichever is earlier); repayment tenure up to 15 years with $0.00 prepayment penalty.",
                    "Horizon Sandbox Bank | Synthetic Educational Brochure | Page 1 of 2",
                ],
                [
                    "HORIZON SANDBOX BANK - OFFICIAL PUBLIC BROCHURE",
                    "Section: Horizon Instant Gold Loan Terms, LTV and Valuation",
                    "- Collateral: Pledge 18K to 24K hallmarked gold jewelry or bank-issued gold coins (max",
                    "  50 grams in coins per borrower); gold bullion bars are excluded.",
                    "- Loan Amount & LTV: $500 to $50,000 up to 75% Loan-to-Value (LTV) based on verified",
                    "  30-day average market gold valuation at branch assay.",
                    "- Indicative APR Range: 7.95% to 9.75% APR fixed for 6 to 36 months (indicative only).",
                    "- Processing & Valuation Fee: 0.50% of loan amount (minimum $25, waived for Premier and",
                    "  Senior Citizen customers); same-day disbursal within 24 hours after assay.",
                    "- Repayment Modes: Bullet repayment (principal at maturity, monthly interest), standard",
                    "  monthly EMI, or Gold Overdraft facility; $0.00 foreclosure penalty after 3 months.",
                    "Horizon Sandbox Bank | Synthetic Educational Brochure | Page 2 of 2",
                ],
            ],
        )
    )

    return generated


if __name__ == "__main__":
    paths = generate_all_sample_pdfs()
    print(f"Generated {len(paths)} multi-page synthetic PDFs in data/corpus/:")
    for p in paths:
        print(f"  - {p.name}")
