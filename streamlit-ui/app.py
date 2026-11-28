"""AI Invoice Auditor dashboard.

Reads audit data from PostgreSQL. All state-changing operations go through the agent API.
"""

import os
from pathlib import Path

import httpx
import pandas as pd
import psycopg
import streamlit as st
from psycopg.rows import dict_row

AGENT_URL = os.getenv("AGENT_URL", "http://localhost:8000").rstrip("/")

HEADER_FIELDS = {
    "invoice_number": "Invoice number",
    "invoice_date": "Invoice date (YYYY-MM-DD)",
    "vendor_name": "Vendor",
    "po_number": "PO number",
    "currency": "Currency (3 letters)",
    "tax_amount": "Tax amount",
    "total_amount": "Total amount",
}
LINE_FIELDS = ["item_code", "description", "quantity", "unit_price", "line_total"]
RECOMMENDATION = {"approve": "Approve", "review": "Needs review", "reject": "Reject"}
ALLOWED_UPLOAD_TYPES = ["pdf", "docx", "png"]
MAX_UPLOAD_BYTES = 20 * 1024 * 1024  # 20 MB limit

st.set_page_config(page_title="AI Invoice Auditor", page_icon="🧾", layout="wide")

st.markdown(
    """
    <style>
      :root {
        --navy: #101d3a;
        --navy-2: #17284f;
        --blue: #155eef;
        --blue-soft: #eef4ff;
        --ink: #101828;
        --muted: #667085;
        --border: #e4e7ec;
        --surface: #ffffff;
        --canvas: #f5f7fb;
        --success: #067647;
        --warning: #b54708;
        --danger: #b42318;
      }

      html, body, [class*="css"] { font-family: Inter, "Segoe UI", Arial, sans-serif; }
      [data-testid="stAppViewContainer"] { background: var(--canvas); }
      [data-testid="stMain"] { color: var(--ink); }
      [data-testid="stMainBlockContainer"] {
        max-width: 1180px;
        padding-top: 2.2rem;
        padding-bottom: 3rem;
      }

      [data-testid="stHeader"] {
        background: rgba(245, 247, 251, 0.92);
        backdrop-filter: blur(8px);
      }

      [data-testid="stSidebar"] {
        background: linear-gradient(180deg, var(--navy) 0%, #0b1730 100%);
        border-right: 1px solid rgba(255, 255, 255, 0.08);
      }
      [data-testid="stSidebar"] [data-testid="stMarkdownContainer"] p,
      [data-testid="stSidebar"] [data-testid="stMarkdownContainer"] h2,
      [data-testid="stSidebar"] [data-testid="stMarkdownContainer"] caption,
      [data-testid="stSidebar"] label { color: #f8fafc !important; }
      [data-testid="stSidebar"] [data-testid="stCaptionContainer"] { color: #cbd5e1 !important; }
      [data-testid="stSidebar"] [role="radiogroup"] label {
        background: transparent;
        border: 1px solid transparent;
        border-radius: 10px;
        margin-bottom: 4px;
        padding: 10px 12px;
        transition: 0.15s ease;
      }
      [data-testid="stSidebar"] [role="radiogroup"] label:hover {
        background: rgba(255, 255, 255, 0.08);
        border-color: rgba(255, 255, 255, 0.12);
      }
      [data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) {
        background: var(--blue);
        border-color: #4779f4;
        box-shadow: 0 8px 20px rgba(21, 94, 239, 0.24);
      }

      h1, h2, h3, h4, p, label, span, div { color: var(--ink); }
      [data-testid="stSidebar"] h2 { letter-spacing: -0.02em; }
      h1 { font-size: 2rem !important; font-weight: 760 !important; letter-spacing: -0.035em; }
      h2 { font-size: 1.25rem !important; font-weight: 700 !important; }

      .page-subtitle {
        color: var(--muted) !important;
        font-size: 0.98rem;
        margin-top: -8px;
        margin-bottom: 20px;
      }

      [data-testid="stMetric"] {
        background: var(--surface);
        border: 1px solid var(--border);
        border-radius: 14px;
        box-shadow: 0 4px 16px rgba(16, 24, 40, 0.05);
        padding: 18px 20px;
      }
      [data-testid="stMetricLabel"] p { color: var(--muted) !important; font-weight: 600; }
      [data-testid="stMetricValue"] { color: var(--ink) !important; }

      div[data-testid="stDataFrame"] {
        background: var(--surface);
        border: 1px solid var(--border);
        border-radius: 12px;
        overflow: hidden;
        box-shadow: 0 3px 12px rgba(16, 24, 40, 0.04);
      }

      [data-testid="stTextInput"] input,
      [data-testid="stTextArea"] textarea,
      [data-testid="stSelectbox"] [data-baseweb="select"] > div,
      [data-testid="stMultiSelect"] [data-baseweb="select"] > div {
        background: var(--surface) !important;
        border-radius: 9px !important;
        border-color: var(--border) !important;
        color: var(--ink) !important;
      }

      div.stButton > button {
        border-radius: 9px;
        min-height: 42px;
        font-weight: 650;
        border: 1px solid #d0d5dd;
        color: var(--ink);
        box-shadow: 0 1px 2px rgba(16, 24, 40, 0.04);
      }
      div.stButton > button[kind="primary"] {
        background: var(--blue) !important;
        border-color: var(--blue) !important;
        color: white !important;
        box-shadow: 0 8px 18px rgba(21, 94, 239, 0.18);
      }
      div.stButton > button[kind="primary"]:hover {
        background: #104ec9 !important;
        border-color: #104ec9 !important;
      }

      [data-testid="stFileUploader"] section {
        background: var(--surface);
        border: 1.5px dashed #b5c7ec;
        border-radius: 14px;
        padding: 18px;
      }
      [data-testid="stFileUploader"] section:hover { border-color: var(--blue); }

      [data-testid="stAlert"] {
        border-radius: 10px;
        border: 1px solid var(--border);
        color: var(--ink);
      }
      [data-testid="stAlert"] [data-testid="stMarkdownContainer"] p { color: var(--ink) !important; }

      [data-testid="stDivider"] { border-color: var(--border); }
      .status-note { color: var(--muted); font-size: 0.88rem; }
      footer { visibility: hidden; }
    </style>
    """,
    unsafe_allow_html=True,
)


def query(sql: str, params: tuple = ()) -> list[dict]:
    with psycopg.connect(
        host=os.environ["DB_HOST"],
        dbname=os.environ["POSTGRES_DB"],
        user=os.environ["POSTGRES_USER"],
        password=os.environ["POSTGRES_PASSWORD"],
        row_factory=dict_row,
    ) as conn:
        return conn.execute(sql, params).fetchall()


def api_error(response: httpx.Response) -> str:
    try:
        payload = response.json()
        return str(payload.get("detail", payload))
    except ValueError:
        return response.text or f"Agent returned HTTP {response.status_code}."


def as_text(value) -> str:
    return "" if value is None else str(value).strip()


def load_invoices() -> list[dict]:
    return query(
        """SELECT i.invoice_id,
                  regexp_replace(i.file_path, '.*/', '') AS file,
                  COALESCE((SELECT hf.corrected_value FROM audit.human_feedback hf
                            WHERE hf.invoice_id = i.invoice_id AND hf.line_number IS NULL
                              AND hf.field_name = 'invoice_number'
                            ORDER BY hf.corrected_at DESC, hf.id DESC LIMIT 1),
                           i.invoice_number) AS invoice_number,
                  COALESCE((SELECT hf.corrected_value FROM audit.human_feedback hf
                            WHERE hf.invoice_id = i.invoice_id AND hf.line_number IS NULL
                              AND hf.field_name = 'vendor_name'
                            ORDER BY hf.corrected_at DESC, hf.id DESC LIMIT 1),
                           i.vendor_name) AS vendor_name,
                  COALESCE((SELECT hf.corrected_value FROM audit.human_feedback hf
                            WHERE hf.invoice_id = i.invoice_id AND hf.line_number IS NULL
                              AND hf.field_name = 'total_amount'
                            ORDER BY hf.corrected_at DESC, hf.id DESC LIMIT 1),
                           i.total_amount::text) AS total_amount,
                  COALESCE((SELECT hf.corrected_value FROM audit.human_feedback hf
                            WHERE hf.invoice_id = i.invoice_id AND hf.line_number IS NULL
                              AND hf.field_name = 'currency'
                            ORDER BY hf.corrected_at DESC, hf.id DESC LIMIT 1),
                           i.currency) AS currency,
                  i.invoice_date, i.processing_status, i.recommendation,
                  (SELECT count(*) FROM audit.discrepancies d
                   WHERE d.invoice_id = i.invoice_id) AS discrepancy_count,
                  i.processed_at
           FROM audit.invoice_audit i
           ORDER BY i.processed_at DESC NULLS LAST, file"""
    )


def show_queue() -> None:
    st.title("Invoice Queue")
    st.markdown(
        '<p class="page-subtitle">Find invoices and identify work requiring attention.</p>',
        unsafe_allow_html=True,
    )

    invoices = load_invoices()
    if not invoices:
        st.info(
            "No invoices have been processed yet. Upload an invoice or place one in the monitored incoming directory."
        )
        return

    df = pd.DataFrame(invoices)
    completed = df[df["processing_status"] == "completed"]
    review_count = int((completed["recommendation"] == "review").sum())
    approved_count = int((completed["recommendation"] == "approve").sum())
    failed_count = int((df["processing_status"] == "failed").sum())
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Total invoices", len(df))
    c2.metric("Approved", approved_count)
    c3.metric("Needs review", review_count)
    c4.metric("Processing failed", failed_count)

    search_col, status_col = st.columns([2, 1])
    search = search_col.text_input(
        "Search invoices", placeholder="Invoice number, vendor, or source file"
    )
    status_filter = status_col.selectbox(
        "Status", ["All", "Approved", "Manual review", "Rejected", "Processing failed"]
    )

    filtered = df.copy()
    if search.strip():
        mask = (
            filtered["invoice_number"]
            .fillna("")
            .astype(str)
            .str.contains(search, case=False)
            | filtered["vendor_name"]
            .fillna("")
            .astype(str)
            .str.contains(search, case=False)
            | filtered["file"].fillna("").astype(str).str.contains(search, case=False)
        )
        filtered = filtered[mask]
    if status_filter == "Processing failed":
        filtered = filtered[filtered["processing_status"] == "failed"]
    elif status_filter != "All":
        recommendation = {
            "Approved": "approve",
            "Manual review": "review",
            "Rejected": "reject",
        }[status_filter]
        filtered = filtered[
            (filtered["processing_status"] == "completed")
            & (filtered["recommendation"] == recommendation)
        ]

    display = filtered[
        [
            "invoice_number",
            "vendor_name",
            "invoice_date",
            "total_amount",
            "currency",
            "recommendation",
            "discrepancy_count",
            "processing_status",
            "file",
        ]
    ].rename(
        columns={
            "invoice_number": "Invoice #",
            "vendor_name": "Vendor",
            "invoice_date": "Date",
            "total_amount": "Amount",
            "currency": "Currency",
            "recommendation": "Recommendation",
            "discrepancy_count": "Discrepancies",
            "processing_status": "Processing status",
            "file": "Source file",
        }
    )
    display["Recommendation"] = (
        display["Recommendation"].map(RECOMMENDATION).fillna("—")
    )
    display["Processing status"] = display["Processing status"].str.title()
    st.dataframe(display, use_container_width=True, hide_index=True)

    st.caption(f"Showing {len(filtered)} of {len(df)} invoices")
    if filtered.empty:
        return

    labels = {
        str(
            row["invoice_id"]
        ): f"{row['invoice_number'] or row['file']} · {row['vendor_name'] or 'Unknown vendor'}"
        for row in filtered.to_dict("records")
    }
    selected = st.selectbox("Open invoice", list(labels), format_func=labels.get)
    if st.button("Open selected invoice", type="primary"):
        st.session_state["selected_invoice_id"] = selected
        st.session_state["navigation"] = "Invoice Review"
        st.rerun()


def show_invoice(invoice_id: str) -> None:
    rows = query(
        "SELECT * FROM audit.invoice_audit WHERE invoice_id = %s", (invoice_id,)
    )
    if not rows:
        st.error("Invoice not found.")
        return
    invoice = rows[0]
    st.title(
        f"Invoice Review · {invoice.get('invoice_number') or 'Unidentified invoice'}"
    )
    st.caption(
        f"{invoice.get('vendor_name') or 'Unknown vendor'} · {invoice.get('file_path') or ''}"
    )

    if invoice["processing_status"] == "failed":
        st.error(
            f"Processing failed: {invoice['error_message'] or 'No error details available.'}"
        )
        return

    left, right = st.columns([1.05, 1])
    with left:
        st.subheader("Validation report")
        if invoice.get("report_html"):
            st.components.v1.html(invoice["report_html"], height=620, scrolling=True)
        elif invoice.get("raw_extracted_text"):
            st.text_area(
                "Extracted source text",
                invoice["raw_extracted_text"],
                height=420,
                disabled=True,
            )
        else:
            st.info("No report is available for this invoice yet.")

    with right:
        st.subheader("Recommendation")
        recommendation = RECOMMENDATION.get(invoice.get("recommendation"), "Pending")
        recommendation_key = invoice.get("recommendation")
        with st.container(border=True):
            st.markdown("### Recommendation")
            if recommendation_key == "approve":
                st.success(f"**{recommendation}**")
            elif recommendation_key == "review":
                st.warning(f"**{recommendation}**")
            elif recommendation_key == "reject":
                st.error(f"**{recommendation}**")
            else:
                st.info(f"**{recommendation}**")
            st.caption(f"Processing status: {invoice['processing_status'].title()}")

        latest = query(
            """SELECT DISTINCT ON (field_name, line_number) field_name, line_number, corrected_value
               FROM audit.human_feedback WHERE invoice_id = %s
               ORDER BY field_name, line_number, corrected_at DESC, id DESC""",
            (invoice_id,),
        )
        corrected = {
            (r["field_name"], r["line_number"]): r["corrected_value"] for r in latest
        }
        st.markdown("**Extracted values and corrections**")
        entered_header = {}
        cols = st.columns(2)
        current_header = {
            k: as_text(corrected.get((k, None), invoice.get(k))) for k in HEADER_FIELDS
        }
        for index, (field, label) in enumerate(HEADER_FIELDS.items()):
            entered_header[field] = cols[index % 2].text_input(
                label, value=current_header[field], key=f"{invoice_id}-{field}"
            )

        lines = query(
            "SELECT * FROM audit.invoice_line_items WHERE invoice_id = %s ORDER BY line_number",
            (invoice_id,),
        )
        current_lines = pd.DataFrame(
            [
                {
                    "line_number": line["line_number"],
                    **{
                        field: as_text(
                            corrected.get((field, line["line_number"]), line.get(field))
                        )
                        for field in LINE_FIELDS
                    },
                }
                for line in lines
            ],
            columns=["line_number"] + LINE_FIELDS,
        )
        entered_lines = st.data_editor(
            current_lines,
            disabled=["line_number"],
            hide_index=True,
            use_container_width=True,
            key=f"{invoice_id}-line-editor",
        )
        who = st.text_input("Auditor", key="auditor-name")
        if st.button(
            "Save corrections and re-validate", type="primary", use_container_width=True
        ):
            changes = [
                {
                    "field_name": field,
                    "line_number": None,
                    "corrected_value": entered_header[field],
                    "corrected_by": who.strip(),
                }
                for field in HEADER_FIELDS
                if entered_header[field] != current_header[field]
            ]
            for index, row in entered_lines.iterrows():
                changes.extend(
                    [
                        {
                            "field_name": field,
                            "line_number": int(row["line_number"]),
                            "corrected_value": as_text(row[field]),
                            "corrected_by": who.strip(),
                        }
                        for field in LINE_FIELDS
                        if as_text(row[field]) != current_lines.loc[index, field]
                    ]
                )
            if not who.strip():
                st.warning("Enter your name before saving corrections.")
            elif not changes:
                st.warning("No values have changed.")
            else:
                try:
                    with st.spinner("Saving corrections and running validation…"):
                        response = httpx.post(
                            f"{AGENT_URL}/invoices/{invoice_id}/revalidate",
                            json={"corrections": changes},
                            timeout=180,
                        )
                    if response.is_success:
                        result = response.json()
                        st.session_state["flash"] = (
                            f"Revalidation completed. Recommendation: "
                            f"{RECOMMENDATION.get(result.get('recommendation'), 'Updated')} · "
                            f"{result.get('discrepancies', '—')} discrepancies."
                        )
                        st.rerun()
                    st.error(api_error(response))
                except httpx.HTTPError as exc:
                    st.error(f"Could not reach the agent service: {exc}")

    st.divider()
    st.subheader("Correction history")
    history = query(
        """SELECT corrected_at, corrected_by, field_name, line_number,
                  original_value, corrected_value, revalidated
           FROM audit.human_feedback WHERE invoice_id = %s ORDER BY id DESC""",
        (invoice_id,),
    )
    if history:
        st.dataframe(pd.DataFrame(history), use_container_width=True, hide_index=True)
    else:
        st.caption("No human corrections have been recorded.")


def show_review() -> None:
    if "flash" in st.session_state:
        st.success(st.session_state.pop("flash"))
    invoices = load_invoices()
    if not invoices:
        st.title("Invoice Review")
        st.info("No invoices are available to review yet.")
        return
    labels = {
        str(
            row["invoice_id"]
        ): f"{row['invoice_number'] or row['file']} · {row['vendor_name'] or 'Unknown vendor'}"
        for row in invoices
    }
    default = st.session_state.get("selected_invoice_id", "")
    options = list(labels)
    index = options.index(default) if default in options else 0
    selected = st.selectbox(
        "Select invoice", options, index=index, format_func=labels.get
    )
    st.session_state["selected_invoice_id"] = selected
    show_invoice(selected)


def show_questions() -> None:
    st.title("Ask Invoices")
    st.markdown(
        '<p class="page-subtitle">Ask questions across your invoice records and validation reports.</p>',
        unsafe_allow_html=True,
    )
    st.caption(
        "Examples: How many invoices were rejected? · Why was INV-1001 flagged? · Which invoices need review?"
    )
    invoices = query(
        "SELECT invoice_id, regexp_replace(file_path, '.*/', '') AS file FROM audit.invoice_audit "
        "WHERE processing_status = 'completed' ORDER BY file"
    )
    labels = {"": "All invoices"} | {
        str(row["invoice_id"]): row["file"] for row in invoices
    }
    scope = st.selectbox(
        "Search scope",
        list(labels),
        format_func=labels.get,
        help="Choose all invoices or restrict the answer to one invoice",
    )
    question = st.text_area(
        "Your question", placeholder="Ask a question about your invoices…", height=100
    )
    if st.button("Ask", type="primary") and question.strip():
        try:
            with st.spinner("Searching invoice records and evidence…"):
                response = httpx.post(
                    f"{AGENT_URL}/ask",
                    json={"question": question, "invoice_id": scope or None},
                    timeout=180,
                )
            if not response.is_success:
                st.error(api_error(response))
                return
            result = response.json()
            st.subheader("Answer")
            with st.container(border=True):
                st.write(result.get("answer", "No answer returned."))
            route = result.get("route")
            st.caption(
                "Answer route: "
                + (
                    "Semantic search (RAG)"
                    if route == "rag"
                    else "Structured database query"
                )
            )
            if result.get("insufficient_evidence"):
                st.warning(
                    "There is not enough supporting evidence to answer this confidently."
                )
            if route == "rag":
                scores = result.get("scores") or {}
                if scores:
                    st.markdown("**Answer quality**")
                    columns = st.columns(min(3, len(scores)))
                    for column, (name, value) in zip(columns, scores.items()):
                        try:
                            column.metric(
                                name.replace("_", " ").title(), f"{float(value):.2f}"
                            )
                        except (TypeError, ValueError):
                            column.metric(name.replace("_", " ").title(), str(value))
                elif result.get("evaluation_status") == "unavailable":
                    st.info(
                        "RAG evaluation is temporarily unavailable. The answer is shown without quality scores."
                    )
            sources = result.get("sources") or []
            if sources:
                st.markdown("**Sources**")
                st.dataframe(
                    pd.DataFrame(sources), use_container_width=True, hide_index=True
                )
        except httpx.HTTPError as exc:
            st.error(f"Could not reach the agent service: {exc}")


def show_upload() -> None:
    st.title("Upload File")
    st.markdown(
        '<p class="page-subtitle">Add an invoice to the processing queue.</p>',
        unsafe_allow_html=True,
    )
    st.info(
        "Supported formats: **PDF, DOCX and PNG** · Maximum size: **20 MB** · The file enters the existing monitored processing workflow."
    )
    uploaded = st.file_uploader(
        "Choose an invoice",
        type=ALLOWED_UPLOAD_TYPES,
        accept_multiple_files=False,
        help="PDF, DOCX, or PNG. One file at a time. Maximum 20 MB.",
    )
    if uploaded:
        st.write(f"**Selected:** {uploaded.name} · {uploaded.size / 1024:.1f} KB")
        if uploaded.size > MAX_UPLOAD_BYTES:
            st.warning(
                f"File size exceeds the 20 MB limit. Current size: {uploaded.size / (1024 * 1024):.1f} MB"
            )
        elif st.button("Upload and process invoice", type="primary"):
            try:
                with st.spinner("Sending invoice to the processing service…"):
                    response = httpx.post(
                        f"{AGENT_URL}/invoices/upload",
                        files={
                            "file": (
                                Path(uploaded.name).name,
                                uploaded.getvalue(),
                                uploaded.type or "application/octet-stream",
                            )
                        },
                        timeout=60,
                    )
                if response.status_code == 202:
                    payload = response.json()
                    st.success(
                        f"Invoice received: {payload.get('filename', uploaded.name)}. It will appear in the Invoice Queue after processing."
                    )
                    st.session_state["navigation"] = "Invoice Queue"
                else:
                    st.error(api_error(response))
            except httpx.HTTPError as exc:
                st.error(f"Could not upload the invoice: {exc}")


# Sidebar navigation
with st.sidebar:
    st.markdown("## 🧾 AI Invoice Auditor")
    st.caption("Invoice validation workspace")
    page = st.radio(
        "Navigation",
        ["Invoice Queue", "Invoice Review", "Ask Invoices", "Upload File"],
        index=["Invoice Queue", "Invoice Review", "Ask Invoices", "Upload File"].index(
            st.session_state.get("navigation", "Invoice Queue")
        ),
        key="navigation_radio",
        label_visibility="collapsed",
    )
    st.session_state["navigation"] = page
    st.divider()
    st.caption("Audit smarter. With confidence.")

try:
    if page == "Invoice Queue":
        show_queue()
    elif page == "Invoice Review":
        show_review()
    elif page == "Ask Invoices":
        show_questions()
    else:
        show_upload()
except (psycopg.Error, KeyError) as exc:
    st.error(
        f"Unable to load dashboard data. Check database configuration and availability. Details: {exc}"
    )
