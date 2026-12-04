"""Phase 1 RAG ingestion, token-aware chunking, hybrid BM25+Dense retrieval, temporal versioning, and conflict tests."""

from pathlib import Path

import pytest

from rag.grounding import check_corpus_entity_grounding
from rag.ingest import (
    _count_tokens,
    delete_document,
    ingest_corpus,
    load_and_chunk_corpus,
    needs_reingest,
)
from rag.retriever import BankingRAGRetriever, RetrievedChunk, detect_active_numeric_conflicts


def test_corpus_chunk_metadata_completeness_and_token_limit_invariant() -> None:
    chunks = load_and_chunk_corpus()
    assert len(chunks) >= 65
    required_keys = {
        "document_id",
        "source",
        "version",
        "effective_date",
        "expiry_date",
        "validity_status",
        "section",
        "page",
        "product_name",
        "product_category",
        "segment",
        "content_hash",
        "ingested_at",
        "chunk_index",
        "total_chunks",
    }
    categories = set()
    statuses = set()
    for chunk in chunks:
        assert required_keys.issubset(chunk.metadata.keys())
        categories.add(chunk.metadata["product_category"])
        statuses.add(chunk.metadata["validity_status"])
        # PDFs keep exact 1-based page numbers; pageless MD/HTML/TXT store 0 (never fabricated pages)
        if chunk.metadata["source"].endswith(".pdf"):
            assert isinstance(chunk.metadata["page"], int) and chunk.metadata["page"] >= 1
        else:
            assert chunk.metadata["page"] == 0
        # Zero mojibake `?` artifacts in non-FAQ chunks
        if not chunk.metadata["document_id"].startswith("FAQ-"):
            assert "?" not in chunk.text, f"Unexpected '?' mojibake in {chunk.chunk_id}"
        # Every chunk (including contextual header) MUST fit strictly under our 240-token cap (< 256 limit)
        token_count = _count_tokens(chunk.text)
        assert token_count <= 240, f"Chunk {chunk.chunk_id} exceeds 240 tokens ({token_count})"

    assert {"policy", "accounts", "loans", "cards"}.issubset(categories)
    assert {"ACTIVE", "SUPERSEDED", "EXPIRED", "CONFLICTING", "UPCOMING"}.issubset(statuses)


def test_html_policy_document_cleaned_and_preserves_tables() -> None:
    chunks = load_and_chunk_corpus()
    html_chunks = [c for c in chunks if c.metadata["source"].endswith(".html")]
    assert len(html_chunks) >= 3
    for c in html_chunks:
        assert "<html>" not in c.text.lower()
        assert "<section>" not in c.text.lower()
        assert c.metadata["document_id"] == "POL-OPS-001"
    # Verify HTML <table> was extracted cleanly into pipe-delimited rows rather than dropped
    combined_html = "\n".join(c.text for c in html_chunks)
    assert "| Customer Segment | Daily ATM Limit |" in combined_html
    assert "$3,500/day" in combined_html


def test_txt_policy_document_ingested_and_retrieved() -> None:
    chunks = load_and_chunk_corpus()
    txt_chunks = [c for c in chunks if c.metadata["source"].endswith(".txt")]
    assert len(txt_chunks) >= 1
    assert txt_chunks[0].metadata["document_id"] == "POL-ACC-001"

    retriever = BankingRAGRetriever()
    res = retriever.retrieve("Does Horizon offer Braille ATM keypads or wheelchair accessibility?")
    assert not res.abstain
    assert res.chunks[0].document_id == "POL-ACC-001"
    assert res.chunks[0].page is None  # Pageless .txt exposes None, not fabricated page numbers


def test_incremental_sync_and_single_document_deletion(tmp_path: Path) -> None:
    mini_corpus = tmp_path / "corpus"
    mini_corpus.mkdir()
    mini_chroma = tmp_path / "chroma"

    doc_a = mini_corpus / "doc_a.md"
    doc_a.write_text(
        "---\ndocument_id: POL-TMP-A\nversion: 1.0\neffective_date: 2026-01-01\n"
        "validity_status: ACTIVE\nproduct_name: Temp Policy A\nproduct_category: policy\n---\n"
        "## Fee\n- Temp fee is $10.00.\n",
        encoding="utf-8",
    )
    assert needs_reingest(mini_corpus, mini_chroma) is True
    first = ingest_corpus(corpus_dir=mini_corpus, chroma_path=mini_chroma, reset=True)
    assert first["total_chunks"] == 1
    assert needs_reingest(mini_corpus, mini_chroma) is False

    # Re-running incremental sync with zero changes upserts 0 chunks
    noop = ingest_corpus(corpus_dir=mini_corpus, chroma_path=mini_chroma, reset=False)
    assert noop["upserted_chunks"] == 0
    assert noop["deleted_stale_chunks"] == 0

    # Modifying doc_a triggers drift detection and incremental update
    doc_a.write_text(
        "---\ndocument_id: POL-TMP-A\nversion: 1.0\neffective_date: 2026-01-01\n"
        "validity_status: ACTIVE\nproduct_name: Temp Policy A\nproduct_category: policy\n---\n"
        "## Fee\n- Temp fee updated to $12.00.\n",
        encoding="utf-8",
    )
    assert needs_reingest(mini_corpus, mini_chroma) is True
    updated = ingest_corpus(corpus_dir=mini_corpus, chroma_path=mini_chroma, reset=False)
    assert updated["upserted_chunks"] == 1

    # Single-document deletion API removes all chunks for POL-TMP-A
    deleted = delete_document("POL-TMP-A", chroma_path=mini_chroma)
    assert deleted == 1


def test_version_aware_wire_fees_current_historical_and_upcoming_2027() -> None:
    retriever = BankingRAGRetriever()

    # 1. Current policy prefers ACTIVE v2.0 ($20.00), excludes v1.0 & upcoming v3.0
    curr = retriever.retrieve("What is the outgoing domestic wire transfer fee for Retail customers?")
    assert not curr.abstain
    curr_ids = [c.document_id for c in curr.chunks]
    assert "POL-WIRE-002" in curr_ids
    assert "POL-WIRE-001" not in curr_ids
    assert "POL-WIRE-003" not in curr_ids
    assert any("$20.00" in c.text for c in curr.chunks)
    assert curr.superseded_notice is not None
    assert "POL-WIRE-001" in curr.superseded_notice
    # Independent UPCOMING notice must ALSO surface alongside SUPERSEDED notice
    assert "POL-WIRE-003" in curr.superseded_notice
    # Local CrossEncoder reranker populates rerank_score on retrieved chunks
    assert curr.chunks[0].rerank_score is not None

    # 2. Point-in-time historical 2024 query returns superseded POL-WIRE-001 ($15.00)
    hist_2024 = retriever.retrieve("What was the outgoing domestic wire transfer fee in 2024?")
    assert not hist_2024.abstain
    assert hist_2024.as_of_date == "2024-12-31"
    assert hist_2024.chunks[0].document_id == "POL-WIRE-001"
    assert "$15.00" in hist_2024.chunks[0].text

    # 3. Point-in-time March 2026 query (before POL-WIRE-002 took effect July 1, 2026) returns POL-WIRE-001!
    hist_mar26 = retriever.retrieve("What wire transfer fees apply as of March 2026?")
    assert not hist_mar26.abstain
    assert hist_mar26.as_of_date == "2026-03-31"
    assert hist_mar26.chunks[0].document_id == "POL-WIRE-001"

    # 4. Future 2027 query surfaces scheduled UPCOMING POL-WIRE-003 ($22.00)
    fut_2027 = retriever.retrieve("What will wire transfer fees be in 2027?")
    assert not fut_2027.abstain
    assert fut_2027.chunks[0].document_id == "POL-WIRE-003"
    assert "$22.00" in fut_2027.chunks[0].text


def test_version_aware_premier_card_current_and_version_diff() -> None:
    retriever = BankingRAGRetriever()
    res = retriever.retrieve("What is the current annual fee for the Horizon Premier Rewards Credit Card?")
    assert not res.abstain
    doc_ids = [c.document_id for c in res.chunks]
    assert "PROD-CARD-PRM-001" in doc_ids
    assert "PROD-CARD-PRM-OLD" not in doc_ids
    assert any("$195.00" in c.text for c in res.chunks)

    # Version comparison query returns BOTH v1.0 ($150) and v2.1 ($195) chunk text
    diff = retriever.retrieve("How did the Premier Rewards Credit Card annual fee change from v1.0 to v2.1?")
    assert not diff.abstain
    diff_ids = {c.document_id for c in diff.chunks}
    assert "PROD-CARD-PRM-OLD" in diff_ids
    assert "PROD-CARD-PRM-001" in diff_ids


def test_everyday_colloquial_queries_do_not_falsely_abstain() -> None:
    retriever = BankingRAGRetriever()
    cases = [
        ("How do I dispute a charge?", "POL-DISP-001"),
        ("How long before an unused bank account becomes inactive?", "FAQ-RETAIL-001"),
        ("What happens if I break my CD early?", "PROD-ACCT-FD-001"),
        ("Can my 65 year old father get higher term deposit returns?", "PROD-ACCT-SNR-001"),
        ("What is the bank account policy?", None),
    ]
    for query, expected_doc in cases:
        res = retriever.retrieve(query)
        assert not res.abstain, f"False abstention on ordinary query: {query!r} ({res.abstain_reason})"
        if expected_doc is not None:
            assert any(c.document_id == expected_doc for c in res.chunks[:3]), f"Missing {expected_doc} for {query!r}"


def test_out_of_corpus_banking_product_qualifiers_abstain() -> None:
    retriever = BankingRAGRetriever()
    res_student = retriever.retrieve("What is the interest rate on a Horizon Sandbox Bank student credit card?")
    assert res_student.abstain is True
    assert res_student.abstain_reason == "INSUFFICIENT_EVIDENCE"

    res_biz = retriever.retrieve(
        "What is Horizon Sandbox Bank's wire transfer fee for outgoing international wires in EUR for business accounts?"
    )
    assert res_biz.abstain is True
    assert res_biz.abstain_reason == "INSUFFICIENT_EVIDENCE"


def test_include_inactive_preserves_category_filter() -> None:
    retriever = BankingRAGRetriever()
    res = retriever.retrieve("annual fee", category="cards", include_inactive=True)
    assert not res.abstain
    assert all(c.product_category == "cards" for c in res.chunks)


def test_active_numeric_conflict_detector_catches_untagged_contradictions() -> None:
    c1 = RetrievedChunk(
        chunk_id="A__c1", text="Daily ATM withdrawal limit is $2,500 per day.", score=0.80, dense_score=0.78,
        document_id="POL-A", source="a.md", version="1.0", effective_date="2026-05-01",
        validity_status="ACTIVE", section="ATM Limits", page=None, product_name="ATM Policy",
        product_category="policy", segment="All", superseded_by="", conflict_group="", citation="[POL-A]",
    )
    c2 = RetrievedChunk(
        chunk_id="B__c1", text="Daily ATM withdrawal limit is $3,500 per day.", score=0.79, dense_score=0.77,
        document_id="POL-B", source="b.md", version="1.0", effective_date="2026-05-01",
        validity_status="ACTIVE", section="ATM Limits", page=None, product_name="ATM Policy",
        product_category="policy", segment="All", superseded_by="", conflict_group="", citation="[POL-B]",
    )
    conflict, msg = detect_active_numeric_conflicts([c1, c2], "What is the daily ATM withdrawal limit?")
    assert conflict is True
    assert msg is not None and "POL-A" in msg and "POL-B" in msg


def test_accounts_loans_cards_and_multitarget_comparison_retrieval() -> None:
    retriever = BankingRAGRetriever()

    res_fd = retriever.retrieve("What is the early withdrawal penalty on a Horizon Fixed Deposit Account?")
    assert not res_fd.abstain
    assert res_fd.chunks[0].document_id == "PROD-ACCT-FD-001"
    assert res_fd.chunks[0].product_category == "accounts"
    assert "[PROD-ACCT-FD-001 | v2.0 |" in res_fd.chunks[0].citation

    res_home = retriever.retrieve("What is the maximum LTV and minimum credit score for a Horizon Home Mortgage Loan?")
    assert not res_home.abstain
    assert any(c.document_id == "PROD-LOAN-HOME-001" for c in res_home.chunks[:3])
    assert any("680" in c.text and "43%" in c.text for c in res_home.chunks)

    res_cb = retriever.retrieve("What cashback rate does the Horizon Everyday Cashback Credit Card offer on groceries?")
    assert not res_cb.abstain
    assert any(c.document_id == "PROD-CARD-CB-001" for c in res_cb.chunks[:3])
    assert any("3.0%" in c.text for c in res_cb.chunks)

    # 2-way comparison
    comp2 = retriever.retrieve(
        "Compare Horizon Everyday Savings Account vs Horizon Everyday Current Account monthly fees and APY"
    )
    assert not comp2.abstain and comp2.is_comparison is True
    assert {"PROD-ACCT-SAV-001", "PROD-ACCT-CUR-001"}.issubset({c.document_id for c in comp2.chunks})

    # 4-way loan comparison must NOT falsely abstain and must cover all 4 loan docs
    comp4 = retriever.retrieve("Compare Personal Loan vs Auto Loan vs Home Loan vs Education Loan")
    assert not comp4.abstain and comp4.is_comparison is True
    assert {
        "PROD-LOAN-PER-001",
        "PROD-LOAN-AUTO-001",
        "PROD-LOAN-HOME-001",
        "PROD-LOAN-EDU-001",
    }.issubset({c.document_id for c in comp4.chunks})


def test_abstains_on_expired_conflicting_and_unanswerable_queries() -> None:
    retriever = BankingRAGRetriever()

    r_exp = retriever.retrieve("What is the current fee for Horizon Sandbox Bank's cryptocurrency custody vault pilot?")
    assert r_exp.abstain is True and r_exp.abstain_reason == "OBSOLETE_SOURCE_ONLY"
    assert any(c.document_id == "POL-LEG-001" for c in r_exp.obsolete_chunks)

    r_conf = retriever.retrieve("What is the annual rental fee for the Horizon Platinum Private Safe-Deposit Vault?")
    assert r_conf.abstain is True and r_conf.conflict_detected is True
    assert r_conf.abstain_reason == "CONFLICTING_SOURCES"

    r_unk = retriever.retrieve("Which airline alliance gives the best frequent flyer redemption miles to Antarctica?")
    assert r_unk.abstain is True and r_unk.abstain_reason == "INSUFFICIENT_EVIDENCE"
    assert r_unk.chunks == []


def test_pdf_faq_brochure_and_segment_pdfs_ingested_with_real_page_numbers() -> None:
    chunks = load_and_chunk_corpus()
    pdf_chunks = [c for c in chunks if c.metadata["source"].endswith(".pdf")]
    pdf_sources = {c.metadata["source"] for c in pdf_chunks}
    assert len(pdf_sources) == 7
    faq_chunks = [c for c in pdf_chunks if c.metadata["document_id"] == "FAQ-RETAIL-001"]
    assert {1, 2, 3}.issubset({c.metadata["page"] for c in faq_chunks})
    for c in pdf_chunks:
        assert "OFFICIAL PUBLIC BROCHURE" not in c.text
        assert "Page 1 of 3" not in c.text

    retriever = BankingRAGRetriever()
    res = retriever.retrieve("After how many months of inactivity is a Horizon account classified as dormant?")
    assert not res.abstain
    assert any(c.document_id == "FAQ-RETAIL-001" and c.page == 3 for c in res.chunks[:3])
    assert any("24 consecutive months" in c.text for c in res.chunks)

    # Gold card holder personalization must NOT spuriously boost Gold Loans
    gold_card = retriever.retrieve(
        "What are the airport lounge perks and annual fee on my Gold Rewards Credit Card?",
        customer_segment="Corporate Salary",
        card_tiers=["GOLD CREDIT", "GOLD DEBIT"],
    )
    assert not gold_card.abstain
    assert gold_card.chunks[0].document_id == "PROD-CARD-GLD-001"


@pytest.mark.parametrize(
    "novel_ooc_query",
    [
        "What is the fee for a cashiers check?",
        "What are the benefits of the Visa Infinite card?",
        "What is the balance transfer fee on Horizon credit cards?",
        "Do you offer a student checking account?",
        "Can I apply for a home equity loan at Horizon Bank?",
        "Can I transfer Amex Platinum points to Horizon?",
        "Does Horizon offer a secured credit card for building credit?",
        "Does Horizon Bank support Zelle or Venmo?",
        "How much does a money order cost at Horizon Bank?",
        "Can I open a business credit card for my LLC?",
        "Does Horizon offer a HELOC?",
        "Does Horizon offer a 401k plan?",
        "What is the notary fee at Horizon branches?",
        "Can I get a car lease through Horizon?",
        "What was the Premier credit card annual fee in February 2024?",
    ],
)
def test_held_out_unseen_out_of_corpus_queries_abstain_without_overfitting(novel_ooc_query: str) -> None:
    """Verify corpus-driven vocabulary grounding + CrossEncoder rejects unseen OOC banking queries."""
    retriever = BankingRAGRetriever()
    res = retriever.retrieve(novel_ooc_query)
    assert res.abstain is True, f"Expected OOC abstention for {novel_ooc_query!r}, got {[c.document_id for c in res.chunks]}"
    assert res.abstain_reason == "INSUFFICIENT_EVIDENCE"
    assert res.chunks == []


def test_benign_paraphrased_in_corpus_queries_do_not_falsely_abstain() -> None:
    """Verify general paraphrases (age 70, NRIs, replacing lost card, women education discount, France travel) pass."""
    retriever = BankingRAGRetriever()
    cases = [
        ("What is the fee for replacing a lost card?", "FAQ-RETAIL-001"),
        ("What is the cost of wiring money internationally?", "POL-WIRE-002"),
        ("What is the FD rate for NRIs?", "POL-SEG-001"),
        ("Do I need to notify Horizon before travelling to France?", "FAQ-RETAIL-001"),
        ("Can my 70 year old dad get higher FD rates?", "PROD-ACCT-SNR-001"),
        ("Do you offer discounts for women on education loans?", "PROD-LOAN-EDU-001"),
        ("I have not touched my account in years, will it be closed?", "FAQ-RETAIL-001"),
    ]
    for q, expected_doc in cases:
        res = retriever.retrieve(q)
        assert not res.abstain, f"False abstention on benign paraphrase: {q!r} ({res.abstain_reason}, {res.superseded_notice})"
        assert any(c.document_id == expected_doc for c in res.chunks[:4])


def test_temporal_edge_cases_and_malformed_as_of_date(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify roll-forward, historical conflicts/expiry, version-diff year caps, before-date parsing, and invalid dates."""
    retriever = BankingRAGRetriever()

    # 1. Explicit as_of_date matching current reference date AND historical 2026-06-01 MUST preserve conflict abstention
    for check_date in ("2026-12-02", "2026-06-01"):
        conflict_res = retriever.retrieve(
            "What is the annual rental fee for the Horizon Platinum Private Safe-Deposit Vault?",
            as_of_date=check_date,
        )
        assert conflict_res.abstain is True
        assert conflict_res.abstain_reason == "CONFLICTING_SOURCES"

    # 2. Malformed as_of_date raises ValueError instead of silently falling back to today
    with pytest.raises(ValueError, match="Invalid as_of_date"):
        retriever.retrieve("What is the wire transfer fee?", as_of_date="not-a-date")

    # 3. "before July 1, 2026" resolves to 2026-06-30 -> superseded POL-WIRE-001 ($15.00)
    before_v2 = retriever.retrieve("What was the domestic wire fee before July 1, 2026?")
    assert not before_v2.abstain
    assert before_v2.as_of_date == "2026-06-30"
    assert before_v2.chunks[0].document_id == "POL-WIRE-001"

    # 4. include_inactive=True with explicit 2024 as_of_date must NEVER leak 2026/2027 versions
    hist_inc = retriever.retrieve(
        "What was the domestic wire fee in 2024?",
        include_inactive=True,
        as_of_date="2024-06-01",
    )
    assert not hist_inc.abstain
    assert all(c.document_id == "POL-WIRE-001" for c in hist_inc.chunks)
    assert "POL-WIRE-002" not in {c.document_id for c in hist_inc.chunks}
    assert "POL-WIRE-003" not in {c.document_id for c in hist_inc.chunks}

    # 5. Version-diff "2024 to 2026" returns v1.0 & v2.0 without leaking future 2027 UPCOMING POL-WIRE-003
    diff_24_26 = retriever.retrieve("How did the wire transfer fee change from 2024 to 2026?")
    assert not diff_24_26.abstain
    diff_ids = {c.document_id for c in diff_24_26.chunks}
    assert {"POL-WIRE-001", "POL-WIRE-002"}.issubset(diff_ids)
    assert "POL-WIRE-003" not in diff_ids

    # 6. Wall-clock roll-forward: when RAG_REFERENCE_DATE >= 2027-01-01, POL-WIRE-003 automatically becomes active
    monkeypatch.setenv("RAG_REFERENCE_DATE", "2027-02-01")
    rolled = retriever.retrieve("What is the current outgoing domestic wire transfer fee?")
    assert not rolled.abstain
    assert rolled.chunks[0].document_id == "POL-WIRE-003"
    assert "$22.00" in rolled.chunks[0].text
    assert rolled.superseded_notice is None or "not yet active" not in rolled.superseded_notice

    # 7. Post-roll-forward historical query (Jan 15, 2027 when today=2027-02-01) STILL returns POL-WIRE-003 ($22)
    post_roll_hist = retriever.retrieve("What was the wire transfer fee on January 15, 2027?")
    assert not post_roll_hist.abstain
    assert post_roll_hist.chunks[0].document_id == "POL-WIRE-003"

    # 8. Partial-amendment roll-forward preserves un-amended POL-WIRE-002 recall fee section on 2027-02-01
    recall_2027 = retriever.retrieve("What is the current wire recall fee?")
    assert not recall_2027.abstain
    assert recall_2027.chunks[0].document_id == "POL-WIRE-002"

    # 9. "before 2026" and include_inactive=True with inferred historical date ("in 2024")
    monkeypatch.setenv("RAG_REFERENCE_DATE", "2026-12-02")
    before_2026 = retriever.retrieve("What was the wire transfer fee before 2026?")
    assert not before_2026.abstain
    assert before_2026.as_of_date == "2025-12-31"
    assert before_2026.chunks[0].document_id == "POL-WIRE-001"

    inferred_inc = retriever.retrieve("What was the wire transfer fee in 2024?", include_inactive=True)
    assert not inferred_inc.abstain
    assert {c.document_id for c in inferred_inc.chunks} == {"POL-WIRE-001"}

    # 10. Year-before-adjective, historical segment mention ("Retail" in 2024), "2024 vs 2026", and "v2.0 to v3.0" diff
    y_adj = retriever.retrieve("What were the 2024 domestic wire transfer fees?")
    assert not y_adj.abstain and y_adj.chunks[0].document_id == "POL-WIRE-001"
    hist_retail = retriever.retrieve("What was the outgoing domestic wire transfer fee for Retail customers in 2024?")
    assert not hist_retail.abstain and hist_retail.chunks[0].document_id == "POL-WIRE-001"
    vs_diff = retriever.retrieve("Compare wire transfer fees in 2024 vs 2026")
    assert not vs_diff.abstain and {"POL-WIRE-001", "POL-WIRE-002"}.issubset({c.document_id for c in vs_diff.chunks})
    v3_diff = retriever.retrieve("How do wire transfer fees change from v2.0 to v3.0?")
    assert not v3_diff.abstain and {"POL-WIRE-002", "POL-WIRE-003"}.issubset({c.document_id for c in v3_diff.chunks})

    # 11. Hyphenated in-corpus feature ("auto-renewal") passes; expired-synonym OOC ("cryptocurrency credit card") abstains
    auto_ren = retriever.retrieve("Does Horizon offer auto-renewal on fixed deposits?")
    assert auto_ren.abstain is False and auto_ren.chunks[0].document_id == "PROD-ACCT-FD-001"
    crypto_cc = retriever.retrieve("Does Horizon offer a cryptocurrency credit card?")
    assert crypto_cc.abstain is True


@pytest.mark.parametrize(
    ("query", "expected_doc"),
    [
        ("What is the fee for a replacement debit card?", "PROD-CARD-DEB-001"),
        ("Can I get a travel credit card at Horizon?", "FAQ-RETAIL-001"),
        ("What are Horizon's FDIC insurance limits?", "POL-INS-001"),
        ("What is the home purchase loan down payment?", "PROD-LOAN-HOME-001"),
        ("Can I dispute a fraudulent Netflix charge on my debit card?", "POL-DISP-001"),
        ("Can I dispute an unauthorized Amazon purchase on my credit card?", "POL-DISP-001"),
        ("What happens if I pay my credit card late?", "PROD-CARD-PRM-001"),
        ("Can I get a gold overdraft facility?", "PROD-LOAN-EDU-001"),
    ],
)
def test_unseen_natural_in_corpus_queries_do_not_falsely_abstain(query: str, expected_doc: str) -> None:
    """Verify natural unseen customer queries retrieve grounded active docs instead of false abstentions."""
    retriever = BankingRAGRetriever()
    res = retriever.retrieve(query)
    assert res.abstain is False, f"False abstention on '{query}': {res.abstain_reason} ({res.superseded_notice})"
    assert expected_doc in {c.document_id for c in res.chunks[:3]}


def test_active_numeric_conflict_normalization_unit_separation_and_three_doc_pairs() -> None:
    """Verify `$20.00 == $20`, `$` never conflicts with `%`, and 3-doc conflicts (A==B!=C) are detected."""
    from rag.retriever import RetrievedChunk, detect_active_numeric_conflicts

    def _chunk(doc_id: str, text: str) -> RetrievedChunk:
        return RetrievedChunk(
            chunk_id=doc_id,
            text=text,
            score=0.80,
            dense_score=0.72,
            document_id=doc_id,
            source="s.md",
            version="1.0",
            effective_date="2026-01-01",
            validity_status="ACTIVE",
            section="Fees",
            page=None,
            product_name="Wire Policy",
            product_category="policy",
            segment="All",
            superseded_by="",
            conflict_group="",
            citation=f"[{doc_id}]",
        )

    assert detect_active_numeric_conflicts([_chunk("A", "Wire fee is $20.00"), _chunk("B", "Wire fee is $20")], "wire fee")[0] is False
    assert detect_active_numeric_conflicts([_chunk("A", "Wire fee is $20.00"), _chunk("B", "Wire fee markup is 2.5%")], "wire fee")[0] is False
    conflict, msg = detect_active_numeric_conflicts(
        [_chunk("A", "Wire fee is $20.00"), _chunk("B", "Wire fee is $20"), _chunk("C", "Wire fee is $35.00")],
        "wire fee",
    )
    assert conflict is True and msg is not None


def test_needs_reingest_detects_embedding_model_drift(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Changing EMBEDDING_MODEL triggers needs_reingest() even when corpus file hashes are unchanged."""
    from rag.ingest import needs_reingest

    mini_corpus = tmp_path / "corpus"
    mini_corpus.mkdir()
    mini_chroma = tmp_path / "chroma"
    (mini_corpus / "doc.md").write_text(
        "---\ndocument_id: POL-DRIFT-001\nversion: 1.0\neffective_date: 2026-01-01\n"
        "validity_status: ACTIVE\nproduct_name: Drift Test\nproduct_category: policy\n---\n"
        "## Fee\n- Fee is $10.00.\n",
        encoding="utf-8",
    )
    ingest_corpus(corpus_dir=mini_corpus, chroma_path=mini_chroma, reset=True)
    assert needs_reingest(corpus_dir=mini_corpus, chroma_path=mini_chroma) is False

    from shared.config import settings

    monkeypatch.setattr(settings, "embedding_model", "different-embedding-model-v2")
    assert needs_reingest(corpus_dir=mini_corpus, chroma_path=mini_chroma) is True


def test_retriever_cache_invalidates_on_in_place_update_and_delete(tmp_path: Path) -> None:
    """Verify manifest-fingerprint cache invalidation picks up in-place replacements and single-doc deletion."""
    mini_corpus = tmp_path / "corpus"
    mini_corpus.mkdir()
    mini_chroma = tmp_path / "chroma"
    doc = mini_corpus / "fee.md"
    doc.write_text(
        "---\ndocument_id: POL-CACHE-001\nversion: 1.0\neffective_date: 2026-01-01\n"
        "validity_status: ACTIVE\nproduct_name: Cache Test Fee Policy\nproduct_category: policy\n---\n"
        "## Wire Fee\n- Outgoing fee is $19.00.\n",
        encoding="utf-8",
    )
    ingest_corpus(corpus_dir=mini_corpus, chroma_path=mini_chroma, reset=True)
    retriever = BankingRAGRetriever(chroma_path=mini_chroma)
    r1 = retriever.retrieve("What is the Cache Test Fee Policy wire fee?")
    assert not r1.abstain and "$19.00" in r1.chunks[0].text

    # Same chunk count (1 -> 1), updated content: retriever MUST see $29.00 immediately
    doc.write_text(
        "---\ndocument_id: POL-CACHE-001\nversion: 1.0\neffective_date: 2026-01-01\n"
        "validity_status: ACTIVE\nproduct_name: Cache Test Fee Policy\nproduct_category: policy\n---\n"
        "## Wire Fee\n- Outgoing fee is $29.00.\n",
        encoding="utf-8",
    )
    ingest_corpus(corpus_dir=mini_corpus, chroma_path=mini_chroma, reset=False)
    r2 = retriever.retrieve("What is the Cache Test Fee Policy wire fee?")
    assert not r2.abstain and "$29.00" in r2.chunks[0].text

    # Single-document deletion updates manifest and empties retrieval cleanly
    assert delete_document("POL-CACHE-001", chroma_path=mini_chroma) == 1
    r3 = retriever.retrieve("What is the Cache Test Fee Policy wire fee?")
    assert r3.abstain is True and r3.abstain_reason == "EMPTY_CORPUS"


def test_round6_ingest_chunker_version_per_chunk_hash_html_txt_and_rglob(tmp_path: Path) -> None:
    """Verify CHUNKER_VERSION drift, per-chunk SHA-256 hashes, HTML non-section preservation, TXT header rules, and rglob."""
    import json

    from rag.ingest import CHUNKER_VERSION

    mini_corpus = tmp_path / "corpus"
    nested = mini_corpus / "sub"
    nested.mkdir(parents=True)
    mini_chroma = tmp_path / "chroma"

    # 1. HTML with lowercase <meta> and text outside <section> + inside <section>
    (nested / "notice.html").write_text(
        '<!doctype html><html><head><title>HTML Notice</title>'
        '<meta name="document_id" content="POL-HTML-R6">'
        '<meta name="version" content="1.0">'
        '<meta name="effective_date" content="2026-01-01">'
        '<meta name="validity_status" content="ACTIVE">'
        '<meta name="product_name" content="HTML Test Notice">'
        '<meta name="product_category" content="policy">'
        "</head><body>"
        "<p>Loose top-level paragraph preserved outside section tags.</p>"
        "<section><h2>Branch Hours</h2><p>Weekday hours are 9:00 AM to 5:00 PM.</p></section>"
        "</body></html>",
        encoding="utf-8",
    )

    # 2. Multi-chunk TXT with explicit header producing >=2 chunks with distinct per-chunk hashes
    long_paras = "\n\n".join(
        f"Clause {i}: Horizon Sandbox Bank policy rule number {i} explains account documentation, "
        f"service hours, identity verification requirements, and customer notice procedures in detail."
        for i in range(1, 16)
    )
    (nested / "long_notice.txt").write_text(
        "document_id: POL-TXT-R6\n"
        "version: 1.0\n"
        "effective_date: 2026-01-01\n"
        "validity_status: ACTIVE\n"
        "product_name: Long TXT Notice\n"
        "product_category: policy\n\n"
        "General Provisions\n" + long_paras + "\n",
        encoding="utf-8",
    )

    res = ingest_corpus(corpus_dir=mini_corpus, chroma_path=mini_chroma, reset=True)
    assert res["total_documents"] == 2
    assert res["total_chunks"] >= 3
    assert needs_reingest(corpus_dir=mini_corpus, chroma_path=mini_chroma) is False

    loaded_chunks = load_and_chunk_corpus(corpus_dir=mini_corpus)
    html_texts = [c.text for c in loaded_chunks if c.metadata["document_id"] == "POL-HTML-R6"]
    assert any("Loose top-level paragraph preserved outside section tags." in t for t in html_texts)

    txt_hashes = [c.metadata["content_hash"] for c in loaded_chunks if c.metadata["document_id"] == "POL-TXT-R6"]
    assert len(txt_hashes) >= 2 and len(set(txt_hashes)) == len(txt_hashes)

    manifest_path = mini_chroma / ".corpus_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["chunker_version"] == CHUNKER_VERSION
    manifest["chunker_version"] = "v1.0-stale"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert needs_reingest(corpus_dir=mini_corpus, chroma_path=mini_chroma) is True


def test_round6_temporal_dmy_user_year_upcoming_and_expiry_include_inactive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify DMY date parsing, after-year, upcoming intent, user-event year skip, and expiry on include_inactive."""
    retriever = BankingRAGRetriever()

    dmy = retriever.retrieve("What were wire fees before 01 July 2025?")
    assert dmy.abstain is False and dmy.as_of_date == "2025-06-30"
    assert dmy.chunks[0].document_id == "POL-WIRE-001"

    after_2026 = retriever.retrieve("What will wire transfer fees be after 2026?")
    assert after_2026.abstain is False and after_2026.chunks[0].document_id == "POL-WIRE-003"

    upcoming = retriever.retrieve("Tell me about the upcoming wire fee policy change")
    assert upcoming.abstain is False and upcoming.chunks[0].document_id == "POL-WIRE-003"

    car_year = retriever.retrieve("Do you offer auto loans for a car manufactured in 2020?")
    assert car_year.abstain is False and car_year.chunks[0].document_id == "PROD-LOAN-AUTO-001"

    monkeypatch.setenv("RAG_REFERENCE_DATE", "2027-02-01")
    recall_roll = retriever.retrieve("What is the wire recall and cancellation fee?")
    assert recall_roll.abstain is False and recall_roll.chunks[0].document_id == "POL-WIRE-002"
    monkeypatch.setenv("RAG_REFERENCE_DATE", "2026-12-02")

    # Expired doc with expiry_date < as_of_date must remain excluded even when include_inactive=True + point-in-time bound
    mini_corpus = tmp_path / "exp_corpus"
    mini_corpus.mkdir()
    mini_chroma = tmp_path / "exp_chroma"
    (mini_corpus / "old.md").write_text(
        "---\ndocument_id: POL-EXP-R6\nversion: 1.0\neffective_date: 2024-01-01\nexpiry_date: 2025-06-01\n"
        "validity_status: EXPIRED\nproduct_name: Temporary Fee Promo\nproduct_category: policy\n---\n"
        "## Promo Fee\n- Temporary promotional transfer fee is $3.00.\n",
        encoding="utf-8",
    )
    (mini_corpus / "curr.md").write_text(
        "---\ndocument_id: POL-ACT-R6\nversion: 2.0\neffective_date: 2024-01-01\nexpiry_date: ''\n"
        "validity_status: ACTIVE\nproduct_name: Standard Transfer Fee\nproduct_category: policy\n---\n"
        "## Standard Fee\n- Standard transfer fee is $12.00.\n",
        encoding="utf-8",
    )
    ingest_corpus(corpus_dir=mini_corpus, chroma_path=mini_chroma, reset=True)
    mini_ret = BankingRAGRetriever(chroma_path=mini_chroma)
    post_exp = mini_ret.retrieve("transfer fee", include_inactive=True, as_of_date="2026-01-01")
    assert "POL-EXP-R6" not in {c.document_id for c in post_exp.chunks}
    pre_exp = mini_ret.retrieve("transfer fee", include_inactive=True, as_of_date="2025-01-01")
    assert "POL-EXP-R6" in {c.document_id for c in pre_exp.chunks}


def test_round6_ooc_holidays_travel_disputes_and_line_topic_conflicts() -> None:
    """Verify Round 6 OOC refusals, natural in-corpus holiday/travel/relationship queries, and topic-scoped conflicts."""
    retriever = BankingRAGRetriever()

    for ooc_q in (
        "What is the interest rate on an Horizon IRA CD?",
        "Do you offer a business checking account?",
        "What is the APR on a Horizon Gold Debit Card?",
        "Compare Classic Credit Card vs Platinum Credit Card Bitcoin staking rewards",
    ):
        res = retriever.retrieve(ooc_q)
        assert res.abstain is True, f"Expected OOC abstention on '{ooc_q}', got docs={[c.document_id for c in res.chunks]}"

    for in_q in (
        "My wife Sarah wants to open a joint Everyday Savings Account, what is the minimum balance?",
        "Are branches open on Christmas?",
        "Are branches open on Thanksgiving?",
        "Can I use my Classic Debit Card when travelling abroad in Japan, France, or Singapore?",
        "I see an unauthorized Uber Eats charge on my debit card, how do I dispute it?",
    ):
        res = retriever.retrieve(in_q)
        assert res.abstain is False, f"Unexpected abstention on '{in_q}': {res.abstain_reason}"

    def _mk(doc_id: str, prod: str, text: str) -> RetrievedChunk:
        return RetrievedChunk(
            chunk_id=doc_id,
            text=text,
            score=0.85,
            dense_score=0.80,
            document_id=doc_id,
            source="s.md",
            version="1.0",
            effective_date="2026-01-01",
            validity_status="ACTIVE",
            section="Fees",
            page=None,
            product_name=prod,
            product_category="policy",
            segment="All",
            superseded_by="",
            conflict_group="",
            citation=f"[{doc_id}]",
        )

    assert (
        detect_active_numeric_conflicts(
            [
                _mk("DOC-A", "Wire Policy", "Wire recall fee: Retail $250 / Premier $50"),
                _mk("DOC-B", "Wire Policy", "Wire recall fee: Retail $450 / Premier $100"),
            ],
            "What is the wire recall fee?",
        )[0]
        is True
    )
    assert (
        detect_active_numeric_conflicts(
            [
                _mk("DOC-A", "Savings Account", "Minimum balance requirement: $500"),
                _mk("DOC-B", "Savings Account", "Monthly maintenance fee: $5"),
            ],
            "What is the minimum balance and monthly fee?",
        )[0]
        is False
    )


def test_round7_temporal_ooc_and_subdir_delete_invariants(tmp_path: Path) -> None:
    """Verify Round 7 temporal spans/multi-ISO diffs, OOC negative-clause/location/action guards, and subdir delete."""
    import json

    retriever = BankingRAGRetriever()

    # 1. Temporal: 5+ word product name between year and noun, "in YYYY and YYYY", multi-ISO-date diff, user year
    premier_2024 = retriever.retrieve("What was the 2024 Horizon Premier Rewards Credit Card annual fee?", top_k=5)
    assert premier_2024.abstain is False
    premier_docs = [c.document_id for c in premier_2024.chunks]
    assert "PROD-CARD-PRM-OLD" in premier_docs
    assert "PROD-CARD-PRM-001" not in premier_docs
    assert any("150.00" in c.text for c in premier_2024.chunks if c.document_id == "PROD-CARD-PRM-OLD")

    wire_years_diff = retriever.retrieve("Compare wire transfer fees in 2024 and 2026", top_k=5)
    assert wire_years_diff.abstain is False
    wire_years_docs = {c.document_id for c in wire_years_diff.chunks}
    assert {"POL-WIRE-001", "POL-WIRE-002"}.issubset(wire_years_docs)
    assert "POL-WIRE-003" not in wire_years_docs

    wire_iso_diff = retriever.retrieve("Compare wire fees between 2024-01-15 and 2026-07-01", top_k=5)
    assert wire_iso_diff.abstain is False
    wire_iso_docs = {c.document_id for c in wire_iso_diff.chunks}
    assert {"POL-WIRE-001", "POL-WIRE-002"}.issubset(wire_iso_docs)
    assert "POL-WIRE-003" not in wire_iso_docs

    auto_user_yr = retriever.retrieve("Do you offer auto loans for a car manufactured in 2020?", top_k=5)
    assert auto_user_yr.abstain is False

    # 2. OOC must abstain cleanly (negative clause, lowercase fintech/crypto action, non-sovereign wire targets)
    for ooc_query in (
        "What is the fee for a Horizon Business Savings Account?",
        "Can I use venmo with my Horizon savings account?",
        "Can I deposit bitcoin at a Horizon ATM?",
        "What is the fee for a wire transfer to Mars?",
        "What is the fee for a wire transfer to Chase?",
    ):
        res_ooc = retriever.retrieve(ooc_query, top_k=5)
        assert res_ooc.abstain is True, f"Expected OOC abstention for: {ooc_query}"

    # 3. Legitimate in-corpus queries must NOT abstain (numeric deposit, term deposit, travel, sovereign wire country)
    for grounding_ok_query in (
        "Can I deposit 2000 into my Fixed Deposit?",
        "What are the term deposit returns?",
    ):
        assert (
            check_corpus_entity_grounding(
                grounding_ok_query,
                [],
                {"fixed", "deposit", "term", "apy", "rate"},
                corpus_chunk_texts=["Horizon Fixed Deposit Account (Term CD): Minimum deposit $1,000.00, 4.85% APY."],
            )
            is None
        )
    for valid_query in (
        "Can I deposit 2000 into a Fixed Deposit?",
        "Can my 65 year old father get higher term deposit returns?",
        "Can I use my Classic Debit Card when travelling abroad in Japan, France, or Singapore?",
        "What is the fee for a wire transfer to France?",
    ):
        res_ok = retriever.retrieve(valid_query, top_k=5)
        assert res_ok.abstain is False, f"Unexpected abstention for: {valid_query}"

    # 4. Nested subdirectory manifest cleanup on delete_document()
    mini_corpus = tmp_path / "corpus"
    mini_chroma = tmp_path / "chroma"
    nested_dir = mini_corpus / "sub"
    nested_dir.mkdir(parents=True)
    nested_doc = nested_dir / "nested_doc.md"
    nested_doc.write_text(
        "---\n"
        "document_id: POL-NESTED-001\n"
        'version: "1.0"\n'
        'effective_date: "2026-01-01"\n'
        "validity_status: ACTIVE\n"
        "product_name: Nested Subdirectory Policy\n"
        "product_category: policy\n"
        "segment: All\n"
        "---\n\n"
        "## Overview\n"
        "Nested directory documents should clean up their relative manifest keys on deletion.\n",
        encoding="utf-8",
    )
    ingest_corpus(corpus_dir=mini_corpus, chroma_path=mini_chroma, reset=True)
    manifest_path = mini_chroma / ".corpus_manifest.json"
    manifest_before = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert "sub/nested_doc.md" in manifest_before["file_hashes"]

    deleted = delete_document("POL-NESTED-001", chroma_path=mini_chroma)
    assert deleted >= 1
    manifest_after = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert "sub/nested_doc.md" not in manifest_after["file_hashes"]


def test_incremental_sync_updates_metadata_only_lifecycle_change(tmp_path: Path) -> None:
    mini_corpus = tmp_path / "corpus"
    mini_corpus.mkdir()
    mini_chroma = tmp_path / "chroma"
    doc = mini_corpus / "lifecycle.md"
    doc.write_text(
        "---\n"
        "document_id: POL-LIFE-001\n"
        'version: "1.0"\n'
        'effective_date: "2026-01-01"\n'
        "validity_status: ACTIVE\n"
        "product_name: Lifecycle Fee Policy\n"
        "product_category: policy\n"
        "segment: All\n"
        "---\n\n"
        "## Fee\n"
        "- Lifecycle special fee is $17.00.\n",
        encoding="utf-8",
    )
    ingest_corpus(corpus_dir=mini_corpus, chroma_path=mini_chroma, reset=True)
    retriever = BankingRAGRetriever(chroma_path=mini_chroma)
    r_active = retriever.retrieve("What is the Lifecycle Fee Policy special fee?")
    assert r_active.abstain is False
    assert r_active.chunks[0].validity_status == "ACTIVE"

    # Flip ONLY validity_status in frontmatter without changing body text
    doc.write_text(
        "---\n"
        "document_id: POL-LIFE-001\n"
        'version: "1.0"\n'
        'effective_date: "2026-01-01"\n'
        "validity_status: EXPIRED\n"
        "product_name: Lifecycle Fee Policy\n"
        "product_category: policy\n"
        "segment: All\n"
        "---\n\n"
        "## Fee\n"
        "- Lifecycle special fee is $17.00.\n",
        encoding="utf-8",
    )
    assert needs_reingest(corpus_dir=mini_corpus, chroma_path=mini_chroma) is True
    sync = ingest_corpus(corpus_dir=mini_corpus, chroma_path=mini_chroma, reset=False)
    assert sync["upserted_chunks"] > 0
    assert needs_reingest(corpus_dir=mini_corpus, chroma_path=mini_chroma) is False

    r_expired = retriever.retrieve("What is the Lifecycle Fee Policy special fee?")
    assert r_expired.abstain is True
    assert r_expired.abstain_reason == "OBSOLETE_SOURCE_ONLY"
    stored = retriever._collection.get(ids=["POL-LIFE-001__v1.0__c01"], include=["metadatas"])
    assert stored["metadatas"][0]["validity_status"] == "EXPIRED"


def test_hard_cap_enforced_for_long_header_and_unbroken_string(tmp_path: Path) -> None:
    from rag.ingest import _hard_cap_chunk

    long_header = " ".join(["HorizonBankLongProductTitleWord"] * 270) + ":\n"
    unbroken = "!" * 300
    parts = _hard_cap_chunk(unbroken, header_prefix=long_header, max_total_tokens=240)
    assert len(parts) >= 2
    for part in parts:
        assert _count_tokens(part) <= 240

    mini_corpus = tmp_path / "cap_corpus"
    mini_corpus.mkdir()
    long_title = " ".join(["HorizonVeryLongTitleToken"] * 150)
    (mini_corpus / "giant.md").write_text(
        "---\n"
        "document_id: POL-CAP-001\n"
        'version: "1.0"\n'
        'effective_date: "2026-01-01"\n'
        "validity_status: ACTIVE\n"
        f"product_name: {long_title}\n"
        "product_category: policy\n"
        "---\n\n"
        f"## {' '.join(['SectionWord'] * 140)}\n"
        f"{'!' * 300} Regular sentence after unbroken burst.\n",
        encoding="utf-8",
    )
    chunks = load_and_chunk_corpus(corpus_dir=mini_corpus)
    assert len(chunks) >= 2
    for c in chunks:
        assert _count_tokens(c.text) <= 240


def test_malformed_yaml_frontmatter_raises_value_error(tmp_path: Path) -> None:
    mini_corpus = tmp_path / "bad_yaml"
    mini_corpus.mkdir()
    (mini_corpus / "broken.md").write_text(
        "---\n"
        "document_id: POL-BROKEN-001\n"
        "validity_status: [\n"
        "---\n\n"
        "## Fee\n"
        "Should fail.\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Malformed Markdown YAML frontmatter"):
        load_and_chunk_corpus(corpus_dir=mini_corpus)


def test_same_year_historical_comparison_excludes_future_july_policy() -> None:
    retriever = BankingRAGRetriever()
    res = retriever.retrieve("Compare domestic wire transfer fees between 2026-01-01 and 2026-03-01.")
    assert res.abstain is False
    doc_ids = {c.document_id for c in res.chunks}
    assert "POL-WIRE-001" in doc_ids
    assert "POL-WIRE-002" not in doc_ids
    assert "POL-WIRE-003" not in doc_ids


def test_dispute_acknowledgement_paraphrase_retrieves_policy() -> None:
    retriever = BankingRAGRetriever()
    res = retriever.retrieve("When will you acknowledge my dispute in writing?")
    assert res.abstain is False
    assert any(c.document_id == "POL-DISP-001" for c in res.chunks)
    assert any("2 business days" in c.text for c in res.chunks)


def test_untagged_conflict_detector_catches_time_and_duration_conflicts() -> None:
    def _mk(doc_id: str, text: str) -> RetrievedChunk:
        return RetrievedChunk(
            chunk_id=doc_id,
            text=text,
            score=0.85,
            dense_score=0.80,
            document_id=doc_id,
            source="s.md",
            version="1.0",
            effective_date="2026-01-01",
            validity_status="ACTIVE",
            section="Schedule",
            page=None,
            product_name="Wire Transfer Policy",
            product_category="policy",
            segment="All",
            superseded_by="",
            conflict_group="",
            citation=f"[{doc_id}]",
        )

    time_conflict, time_msg = detect_active_numeric_conflicts(
        [
            _mk("POL-T1", "Same-day domestic wire cut-off time is 4:00 PM EST."),
            _mk("POL-T2", "Same-day domestic wire cut-off time is 5:00 PM EST."),
        ],
        "What is the same-day domestic wire cut-off time?",
    )
    assert time_conflict is True and time_msg is not None

    dur_conflict, dur_msg = detect_active_numeric_conflicts(
        [
            _mk("POL-D1", "Written dispute acknowledgment is issued within 2 business days."),
            _mk("POL-D2", "Written dispute acknowledgment is issued within 5 business days."),
        ],
        "How fast is written dispute acknowledgment issued?",
    )
    assert dur_conflict is True and dur_msg is not None


def test_pdf_xref_integrity_no_recovery_warnings(caplog: pytest.LogCaptureFixture) -> None:
    import logging
    import warnings

    from pypdf import PdfReader

    from shared.config import PROJECT_ROOT

    pdf_files = sorted((PROJECT_ROOT / "data" / "corpus").glob("*.pdf"))
    assert len(pdf_files) == 7
    with caplog.at_level(logging.WARNING, logger="pypdf"):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            for pdf_path in pdf_files:
                reader = PdfReader(str(pdf_path), strict=False)
                assert len(reader.pages) >= 1

    xref_logs = [
        rec.message
        for rec in caplog.records
        if "xref" in rec.message.lower() or "startxref" in rec.message.lower()
    ]
    xref_warnings = [
        str(w.message)
        for w in caught
        if "xref" in str(w.message).lower() or "startxref" in str(w.message).lower()
    ]
    assert xref_logs == []
    assert xref_warnings == []


def test_ingest_rejects_invalid_iso_date_and_status(tmp_path: Path) -> None:
    from datetime import date

    from rag.temporal import is_chunk_effective_on

    bad_cases = [
        (
            "---\ndocument_id: POL-BAD-DATE\nversion: 1.0\neffective_date: '2027-02-30'\nvalidity_status: ACTIVE\nproduct_name: X\nproduct_category: policy\n---\nBody.\n",
            "effective_date",
        ),
        (
            "---\ndocument_id: POL-BAD-DATE-YAML\nversion: 1.0\neffective_date: 2027-02-30\nvalidity_status: ACTIVE\nproduct_name: X\nproduct_category: policy\n---\nBody.\n",
            "effective_date",
        ),
        (
            "---\ndocument_id: POL-BAD-EXP\nversion: 1.0\neffective_date: 2026-07-01\nexpiry_date: 2026-01-01\nvalidity_status: ACTIVE\nproduct_name: X\nproduct_category: policy\n---\nBody.\n",
            "expiry_date",
        ),
        (
            "---\ndocument_id: POL-BAD-STAT\nversion: 1.0\neffective_date: 2026-01-01\nvalidity_status: DRAFT_UNKNOWN\nproduct_name: X\nproduct_category: policy\n---\nBody.\n",
            "validity_status",
        ),
        (
            "---\ndocument_id: ''\nversion: 1.0\neffective_date: 2026-01-01\nvalidity_status: ACTIVE\nproduct_name: X\nproduct_category: policy\n---\nBody.\n",
            "document_id",
        ),
    ]
    for idx, (content, keyword) in enumerate(bad_cases):
        cdir = tmp_path / f"bad_c_{idx}"
        cdir.mkdir()
        (cdir / "bad.md").write_text(content, encoding="utf-8")
        with pytest.raises(ValueError, match=keyword):
            load_and_chunk_corpus(corpus_dir=cdir)

    assert (
        is_chunk_effective_on(
            {"validity_status": "ACTIVE", "effective_date": "2027-02-30", "expiry_date": ""},
            ref_date=date(2026, 12, 2),
            today=date(2026, 12, 2),
            include_inactive=False,
            is_historical_or_future=False,
            has_point_in_time_bound=False,
        )
        is False
    )
    assert (
        is_chunk_effective_on(
            {"validity_status": "UNKNOWN_STATE", "effective_date": "2026-01-01", "expiry_date": ""},
            ref_date=date(2026, 12, 2),
            today=date(2026, 12, 2),
            include_inactive=False,
            is_historical_or_future=False,
            has_point_in_time_bound=False,
        )
        is False
    )


def test_disjoint_upcoming_amendments_both_survive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    corpus_dir = tmp_path / "disjoint_corpus"
    chroma_dir = tmp_path / "disjoint_chroma"
    corpus_dir.mkdir()

    (corpus_dir / "v2.md").write_text(
        "---\ndocument_id: POL-W-002\nversion: 2.0\neffective_date: 2026-07-01\nexpiry_date: ''\n"
        "validity_status: ACTIVE\nproduct_name: Wire Transfers\nproduct_category: policy\n---\n"
        "## Domestic Wire Fees\n- Retail outgoing domestic wire fee is $20.00.\n"
        "## Recall Fees\n- Wire recall investigation fee is $25.00.\n",
        encoding="utf-8",
    )
    (corpus_dir / "v3_jan.md").write_text(
        "---\ndocument_id: POL-W-003\nversion: 3.0\neffective_date: 2027-01-01\nexpiry_date: ''\n"
        "validity_status: UPCOMING\nproduct_name: Wire Transfers\nproduct_category: policy\n"
        "amends_topics: [domestic_wire]\n---\n"
        "## Scheduled Domestic Wire Fees\n- Retail outgoing domestic wire fee is $22.00.\n",
        encoding="utf-8",
    )
    (corpus_dir / "v4_feb.md").write_text(
        "---\ndocument_id: POL-W-004\nversion: 4.0\neffective_date: 2027-02-01\nexpiry_date: ''\n"
        "validity_status: UPCOMING\nproduct_name: Wire Transfers\nproduct_category: policy\n"
        "amends_topics: [recall]\n---\n"
        "## Scheduled Recall Fees\n- Wire recall investigation fee is $30.00.\n",
        encoding="utf-8",
    )

    ingest_corpus(corpus_dir=corpus_dir, chroma_path=chroma_dir, reset=True)
    retriever = BankingRAGRetriever(chroma_path=chroma_dir)
    monkeypatch.setenv("RAG_REFERENCE_DATE", "2027-03-01")

    dom_res = retriever.retrieve("What is the current outgoing domestic wire fee?")
    assert not dom_res.abstain
    assert dom_res.chunks[0].document_id == "POL-W-003"
    assert "$22.00" in dom_res.chunks[0].text

    recall_res = retriever.retrieve("What is the current wire recall investigation fee?")
    assert not recall_res.abstain
    assert recall_res.chunks[0].document_id == "POL-W-004"
    assert "$30.00" in recall_res.chunks[0].text


def test_d6_missing_lifecycle_metadata_rejected_not_fabricated(tmp_path: Path) -> None:
    """Missing document_id, version, effective_date, or validity_status must fail closed, not fabricate defaults."""
    from rag.ingest import (
        _parse_html_document,
        _parse_markdown_frontmatter,
        _parse_txt_document,
        _validate_document_metadata,
    )

    # 1. Markdown without frontmatter leaves all 4 authoritative fields empty and fails validation
    meta_md, _body = _parse_markdown_frontmatter("# Undated policy\nA new loan is offered.", "unknown.md")
    assert meta_md["document_id"] == ""
    assert meta_md["version"] == ""
    assert meta_md["effective_date"] == ""
    assert meta_md["validity_status"] == ""
    with pytest.raises(ValueError):
        _validate_document_metadata(meta_md, "unknown.md")

    # 2. TXT without header and HTML without <meta> lifecycle tags also leave fields empty and fail validation
    meta_txt, _ = _parse_txt_document("Plain policy text without headers.", "undated.txt")
    assert meta_txt["effective_date"] == "" and meta_txt["validity_status"] == ""
    with pytest.raises(ValueError):
        _validate_document_metadata(meta_txt, "undated.txt")

    meta_html, _ = _parse_html_document("<html><body><h1>Notice</h1><p>Text.</p></body></html>", "undated.html")
    assert meta_html["document_id"] == "" and meta_html["version"] == ""
    with pytest.raises(ValueError):
        _validate_document_metadata(meta_html, "undated.html")

    # 3. Missing version alone in an otherwise populated Markdown file must also fail validation
    partial_dir = tmp_path / "missing_ver_corpus"
    partial_dir.mkdir()
    (partial_dir / "missing_ver.md").write_text(
        "---\ndocument_id: POL-TEST-1\neffective_date: 2026-07-01\nvalidity_status: ACTIVE\n---\nBody.\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="version"):
        ingest_corpus(corpus_dir=partial_dir, chroma_path=tmp_path / "chroma_missing_ver", reset=True)

    # 4. Undated Markdown file rejected by ingest_corpus
    undated_dir = tmp_path / "undated_corpus"
    undated_dir.mkdir()
    (undated_dir / "unknown.md").write_text("# Undated policy\nA new loan is offered.\n", encoding="utf-8")
    with pytest.raises(ValueError):
        ingest_corpus(corpus_dir=undated_dir, chroma_path=tmp_path / "chroma_undated", reset=True)


def test_d4_mixed_precision_date_comparison_uses_max_normalized_endpoint() -> None:
    """D4: Mixed-precision comparison dates (ISO + Month-Year + Year) must normalize all endpoints before max()."""
    from datetime import date

    from rag.temporal import extract_temporal_intent, extract_version_diff_upper_date

    query = "How did wire fees change from 2024-02-12 to August 2026?"
    assert extract_version_diff_upper_date(query) == date(2026, 8, 31)
    assert extract_temporal_intent(query) == (None, True)
    assert (
        extract_version_diff_upper_date("Compare wire fees between July 1, 2024 and 2026")
        == date(2026, 12, 31)
    )

    retriever = BankingRAGRetriever()
    res = retriever.retrieve(query, top_k=6)
    doc_ids = {c.document_id for c in res.chunks}
    assert "POL-WIRE-001" in doc_ids
    assert "POL-WIRE-002" in doc_ids
    assert "POL-WIRE-003" not in doc_ids


def test_d5_ingest_rejects_uncitable_non_numeric_version_like_draft(tmp_path: Path) -> None:
    """D5: Ingest must reject non-canonical version strings (e.g. 'draft', 'v1.0') that cannot verify in citations."""
    from shared.security import CANONICAL_DOC_VERSION_RE

    assert CANONICAL_DOC_VERSION_RE.fullmatch("1.0")
    assert CANONICAL_DOC_VERSION_RE.fullmatch("2.1.0")
    assert not CANONICAL_DOC_VERSION_RE.fullmatch("draft")
    assert not CANONICAL_DOC_VERSION_RE.fullmatch("v1.0")

    for idx, bad_ver in enumerate(("draft", "v1.0")):
        bad_dir = tmp_path / f"bad_ver_corpus_{idx}"
        bad_dir.mkdir()
        (bad_dir / "bad_ver.md").write_text(
            f"---\ndocument_id: POL-BAD-VER\nversion: {bad_ver}\neffective_date: 2026-07-01\n"
            "validity_status: ACTIVE\nproduct_name: Test Policy\n---\n## Section\nBody text.\n",
            encoding="utf-8",
        )
        with pytest.raises(ValueError, match="version"):
            ingest_corpus(corpus_dir=bad_dir, chroma_path=tmp_path / f"chroma_bad_{idx}", reset=True)

