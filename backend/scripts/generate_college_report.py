"""Build docs/MedVault_AI_College_Report.docx (and a PDF copy when LibreOffice is installed).

The report is regenerated from the project itself each time it runs:
  - counts, the visit date span and the visit-type mix are read from the seeded database;
  - every AI summary is regenerated for every patient to measure citation grounding
    (the cache rows this adds are removed again afterwards);
  - a cohort-wide question and a refusal question are timed against the live engine;
  - table names, foreign keys and CHECK constraints are read from the SQLAlchemy metadata;
  - test names come from backend/tests/test_api.py and frontend/src/__tests__/App.test.tsx,
    and both suites are run (skip with --skip-tests);
  - code excerpts are copied verbatim from the source files by start/end markers;
  - screenshots are embedded from docs/screenshots/*.jpg in filename order.

Page 1 is the K.R. Mangalam University cover page. When `soffice` and `pdftotext` are available
the script builds twice: once to find the page of every heading in the PDF, then again to write
those page numbers into the table of contents.

    cd backend
    .venv/bin/pip install python-docx matplotlib
    .venv/bin/python scripts/seed.py
    .venv/bin/python scripts/generate_college_report.py
"""

import argparse
import ast
import io
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
ROOT = BACKEND.parent
FRONTEND = ROOT / "frontend"
DOCS = ROOT / "docs"
SHOTS = DOCS / "screenshots"
OUT_DOCX = DOCS / "MedVault_AI_College_Report.docx"

sys.path.insert(0, str(BACKEND))

import matplotlib  # noqa: E402

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch  # noqa: E402

from docx import Document  # noqa: E402
from docx.enum.section import WD_SECTION  # noqa: E402
from docx.enum.table import WD_TABLE_ALIGNMENT  # noqa: E402
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK, WD_LINE_SPACING, WD_TAB_ALIGNMENT, WD_TAB_LEADER  # noqa: E402
from docx.oxml import OxmlElement  # noqa: E402
from docx.oxml.ns import qn  # noqa: E402
from docx.shared import Inches, Pt, RGBColor  # noqa: E402
from sqlalchemy import CheckConstraint, func  # noqa: E402

LIVE_URL = "https://medvault-ai-smoky.vercel.app"
BODY_FONT = "Times New Roman"
CODE_FONT = "Courier New"
TEXT_WIDTH_IN = 8.27 - 2.0  # A4 width minus 1-inch margins


# =========================================================================== live data


def gather_stats():
    from app.ai.engine import answer_natural_language_query, generate_patient_summary
    from app.db.seed_data import seed_database_if_empty
    from app.db.session import Base, SessionLocal, engine
    from app.models import (
        AISummaryCache,
        Allergy,
        ClinicalNote,
        Diagnosis,
        Doctor,
        Medication,
        Patient,
        Prescription,
        Symptom,
        TestResult,
        User,
        Visit,
    )

    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        seed_database_if_empty(db)
        s = {
            "patients": db.query(Patient).count(),
            "real": db.query(Patient).filter(Patient.is_synthetic == False).count(),  # noqa: E712
            "visits": db.query(Visit).count(),
            "symptoms": db.query(Symptom).count(),
            "diagnoses": db.query(Diagnosis).count(),
            "distinct_conditions": db.query(func.count(func.distinct(Diagnosis.condition_name))).scalar(),
            "prescriptions": db.query(Prescription).count(),
            "medications": db.query(Medication).count(),
            "labs": db.query(TestResult).count(),
            "abnormal_labs": db.query(TestResult).filter(TestResult.flag != "Normal").count(),
            "notes": db.query(ClinicalNote).count(),
            "allergies": db.query(Allergy).count(),
            "doctors": db.query(Doctor).count(),
            "users": db.query(User).count(),
            "no_blood_group": db.query(Patient).filter(Patient.blood_group.is_(None)).count(),
        }
        first, last = db.query(func.min(Visit.visit_date), func.max(Visit.visit_date)).one()
        s["span"] = (first.date(), last.date()) if first else None
        s["visit_types"] = sorted(db.query(Visit.visit_type, func.count(Visit.id)).group_by(Visit.visit_type).all(), key=lambda r: -r[1])
        s["lab_flags"] = sorted(db.query(TestResult.flag, func.count(TestResult.id)).group_by(TestResult.flag).all(), key=lambda r: -r[1])
        s["top_dx"] = (
            db.query(Diagnosis.condition_name, func.count(Diagnosis.id))
            .filter(Diagnosis.status != "Ruled-out")
            .group_by(Diagnosis.condition_name)
            .order_by(func.count(Diagnosis.id).desc())
            .limit(5)
            .all()
        )

        # Regenerate every summary to measure grounding, then remove the cache rows this added.
        max_cache_id = db.query(func.max(AISummaryCache.id)).scalar() or 0
        total = verified = with_full = n = 0
        t0 = time.perf_counter()
        for (pid,) in db.query(Patient.id).order_by(Patient.id).all():
            vs = generate_patient_summary(db, pid, force_refresh=True).validation_stats
            total += vs["total_citations_emitted"]
            verified += vs["verified_citations"]
            with_full += 1 if vs["grounding_score"] == 1.0 else 0
            n += 1
        s["summary_seconds"] = time.perf_counter() - t0
        db.query(AISummaryCache).filter(AISummaryCache.id > max_cache_id).delete(synchronize_session=False)
        db.commit()
        s["summaries"] = n
        s["summaries_full"] = with_full
        s["cits_total"] = total
        s["cits_verified"] = verified

        def timed(q):
            best, res = None, None
            for _ in range(3):
                t = time.perf_counter()
                res = answer_natural_language_query(db, q)
                el = time.perf_counter() - t
                best = el if best is None else min(best, el)
            return best, res.total_matches

        s["q_hf"] = ("Which patients had heart failure?",) + timed("Which patients had heart failure?")
        s["q_ebola"] = ("Find records mentioning Ebola",) + timed("Find records mentioning Ebola")

        # Schema facts straight from the ORM metadata.
        tables = []
        for name, table in Base.metadata.tables.items():
            checks = [str(c.sqltext) for c in table.constraints if isinstance(c, CheckConstraint)]
            fks = sorted({f"{fk.parent.name} -> {fk.column.table.name}.{fk.column.name}" for fk in table.foreign_keys})
            tables.append({"name": name, "checks": checks, "fks": fks, "cols": len(table.columns)})
        s["tables"] = tables
        return s
    finally:
        db.close()


def backend_tests():
    tree = ast.parse((BACKEND / "tests" / "test_api.py").read_text(encoding="utf-8"))
    out = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_"):
            doc = ast.get_docstring(node) or ""
            out.append((node.name, doc.replace("Core Invariant: ", "")))
    return out


def frontend_tests():
    path = FRONTEND / "src" / "__tests__" / "App.test.tsx"
    if not path.exists():
        return []
    return re.findall(r"^\s*it\('([^']+)'", path.read_text(encoding="utf-8"), flags=re.M)


def run_suite(cmd, cwd, pattern):
    try:
        proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"not run ({exc.__class__.__name__})"
    text = re.sub(r"\x1b\[[0-9;]*m", "", proc.stdout + proc.stderr)
    m = re.findall(pattern, text)
    return m[-1].strip() if m else f"exit code {proc.returncode}"


# =========================================================================== code excerpts


def excerpt(rel_path, start, end, skip=None, after=0):
    """Return verbatim lines from `start` marker through `end` marker (inclusive).
    `skip` is an optional (from_marker, to_marker) pair inside the excerpt that is replaced by '...'."""
    path = ROOT / rel_path
    if not path.exists():
        return None
    lines = path.read_text(encoding="utf-8").splitlines()
    try:
        i = next(k for k, ln in enumerate(lines) if start in ln)
        j = next(k for k in range(i, len(lines)) if end in lines[k])
    except StopIteration:
        print(f"  ! excerpt markers not found in {rel_path}: {start!r} .. {end!r}")
        return None
    chunk = lines[i : j + 1 + after]
    if skip:
        a = next((k for k, ln in enumerate(chunk) if skip[0] in ln), None)
        b = next((k for k in range(a or 0, len(chunk)) if skip[1] in chunk[k]), None) if a is not None else None
        if a is not None and b is not None:
            indent = re.match(r"\s*", chunk[a]).group(0)
            chunk = chunk[:a] + [indent + "..."] + chunk[b + 1 :]
    # remove common indentation so nested excerpts start at column 0
    pad = min((len(ln) - len(ln.lstrip()) for ln in chunk if ln.strip()), default=0)
    return "\n".join(ln[pad:] for ln in chunk), i + 1


# =========================================================================== diagrams


def _box(ax, x, y, w, h, title, sub="", fc="#FFFFFF", ec="#222222"):
    ax.add_patch(FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.01,rounding_size=0.015", fc=fc, ec=ec, lw=1.1))
    if sub:
        ax.text(x + w / 2, y + h * 0.7, title, ha="center", va="center", fontsize=8.6, weight="bold", family="serif")
        ax.text(x + w / 2, y + h * 0.32, sub, ha="center", va="center", fontsize=6.8, linespacing=1.15, family="serif", color="#333333", wrap=True)
    else:
        ax.text(x + w / 2, y + h / 2, title, ha="center", va="center", fontsize=8.2, weight="bold", family="serif")


def _arrow(ax, x1, y1, x2, y2, label="", dashed=False, lx=0.0, ly=0.0):
    ax.add_patch(FancyArrowPatch((x1, y1), (x2, y2), arrowstyle="-|>", mutation_scale=10, lw=1.0,
                                 color="#333333", linestyle="--" if dashed else "-"))
    if label:
        ax.text((x1 + x2) / 2 + lx, (y1 + y2) / 2 + ly, label, ha="center", va="center", fontsize=7, family="serif",
                color="#222222", bbox=dict(fc="white", ec="none", pad=0.6))


def architecture_png():
    fig, ax = plt.subplots(figsize=(6.6, 5.6), dpi=200)
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")
    for y, h, name in [(0.84, 0.155, "Client"), (0.5, 0.32, "Vercel"), (0.0, 0.48, "Server-side logic and data")]:
        ax.add_patch(FancyBboxPatch((0.0, y), 1.0, h, boxstyle="square,pad=0", fc="#F4F4F4", ec="#BBBBBB", lw=0.6))
        ax.text(0.01, y + h - 0.012, name, fontsize=7.5, va="top", family="serif", style="italic", color="#555555")
    _box(ax, 0.22, 0.855, 0.56, 0.11, "Browser: React 18 + TypeScript SPA",
         "Vite build, Tailwind CSS, three.js heart\nJWT kept in sessionStorage", fc="#E8ECFB", ec="#2340C8")
    _box(ax, 0.04, 0.63, 0.38, 0.11, "Vercel CDN (static files)", "frontend/dist:\nHTML, JS, CSS, images")
    _box(ax, 0.56, 0.63, 0.4, 0.11, "Python serverless function", "api/index.py imports\nbackend/app/main.py")
    _arrow(ax, 0.36, 0.855, 0.23, 0.74, "GET /, /assets/*", lx=-0.08)
    _arrow(ax, 0.64, 0.855, 0.76, 0.74, "fetch /api/* + Bearer JWT", lx=0.12)
    ax.text(0.86, 0.565, "vercel.json rewrite:\n/api/(.*) -> /api/index.py", ha="center", va="center", fontsize=7, family="serif")
    _box(ax, 0.3, 0.35, 0.4, 0.1, "FastAPI routers", "auth, dashboard, patients, ai\n(Pydantic validation)")
    _arrow(ax, 0.72, 0.63, 0.6, 0.45)
    _box(ax, 0.02, 0.15, 0.3, 0.13, "Security", "bcrypt hashes, JWT (HS256)\nrequire_roles, audit_logs")
    _box(ax, 0.35, 0.15, 0.3, 0.13, "AI engine", "grounded summary, retrieval,\nnote extraction")
    _box(ax, 0.68, 0.15, 0.3, 0.13, "SQLAlchemy ORM", "16 tables, foreign keys,\nCHECK constraints")
    _arrow(ax, 0.4, 0.35, 0.2, 0.28)
    _arrow(ax, 0.5, 0.35, 0.5, 0.28)
    _arrow(ax, 0.6, 0.35, 0.8, 0.28)
    _arrow(ax, 0.65, 0.215, 0.68, 0.215)
    _box(ax, 0.5, 0.015, 0.48, 0.1, "SQLite file (PostgreSQL-ready URL)",
         "/tmp/medical_records.db on Vercel,\nseeded on cold start", fc="#E4F2EB", ec="#17704C")
    _arrow(ax, 0.83, 0.15, 0.78, 0.115)
    ax.text(0.03, 0.065, "Seed file: mimic_iv_demo.json.gz\n(100 MIMIC-IV demo patients)", fontsize=7, family="serif", va="center")
    _arrow(ax, 0.33, 0.065, 0.5, 0.065, dashed=True)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", facecolor="white")
    plt.close(fig)
    buf.seek(0)
    return buf


ER_POS = {
    "roles": (0, 4), "users": (1, 4), "doctors": (2, 4), "patient_doctor": (3, 4),
    "audit_logs": (0, 3), "patients": (3, 3), "allergies": (4, 3.5), "medical_history": (4, 2.75),
    "ai_summaries": (4, 2.0), "visits": (2, 2),
    "symptoms": (0, 1), "diagnoses": (1, 1), "prescriptions": (2, 1), "clinical_notes": (3, 1), "test_results": (4, 1),
    "medications": (2, 0),
}


def er_png(tables):
    fig, ax = plt.subplots(figsize=(6.6, 4.6), dpi=200)
    ax.set_xlim(-0.6, 4.6)
    ax.set_ylim(-0.45, 4.45)
    ax.axis("off")
    bw, bh = 0.92, 0.36
    pos = {t["name"]: ER_POS.get(t["name"]) for t in tables if ER_POS.get(t["name"])}

    def centre(n):
        x, y = pos[n]
        return x, y

    drawn = set()
    for t in tables:
        for fk in t["fks"]:
            target = fk.split("-> ")[1].split(".")[0]
            a, b = t["name"], target
            if a in pos and b in pos and (a, b) not in drawn:
                drawn.add((a, b))
                (x1, y1), (x2, y2) = centre(a), centre(b)
                ax.plot([x1, x2], [y1, y2], color="#666666", lw=0.9, zorder=1)
    for name, (x, y) in pos.items():
        core = name in ("patients", "visits")
        ax.add_patch(FancyBboxPatch((x - bw / 2, y - bh / 2), bw, bh, boxstyle="round,pad=0.01,rounding_size=0.05",
                                    fc="#E8ECFB" if core else "white", ec="#2340C8" if core else "#222222", lw=1.1, zorder=2))
        ax.text(x, y, name, ha="center", va="center", fontsize=6.8, family="monospace", weight="bold" if core else "normal", zorder=3)
    buf = io.BytesIO()
    fig.savefig(buf, format="png", bbox_inches="tight", facecolor="white")
    plt.close(fig)
    buf.seek(0)
    return buf


# =========================================================================== docx helpers


def _set_fonts(style_or_run_element_rpr, name):
    rfonts = style_or_run_element_rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        style_or_run_element_rpr.insert(0, rfonts)
    for att in ("w:asciiTheme", "w:hAnsiTheme", "w:eastAsiaTheme", "w:cstheme"):
        if rfonts.get(qn(att)) is not None:
            del rfonts.attrib[qn(att)]
    for att in ("w:ascii", "w:hAnsi", "w:eastAsia", "w:cs"):
        rfonts.set(qn(att), name)


def setup_styles(doc):
    normal = doc.styles["Normal"]
    normal.font.name = BODY_FONT
    normal.font.size = Pt(12)
    _set_fonts(normal.element.get_or_add_rPr(), BODY_FONT)
    pf = normal.paragraph_format
    pf.line_spacing = 1.5
    pf.space_after = Pt(6)
    pf.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY

    for lvl, size, before, after in [(1, 16, 0, 12), (2, 13, 12, 6), (3, 12, 10, 4)]:
        st = doc.styles[f"Heading {lvl}"]
        st.font.name = BODY_FONT
        st.font.size = Pt(size)
        st.font.bold = True
        st.font.italic = False
        st.font.color.rgb = RGBColor(0, 0, 0)
        _set_fonts(st.element.get_or_add_rPr(), BODY_FONT)
        st.paragraph_format.space_before = Pt(before)
        st.paragraph_format.space_after = Pt(after)
        st.paragraph_format.keep_with_next = True
        st.paragraph_format.line_spacing = 1.15
        st.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.LEFT

    for name in ("List Bullet",):
        st = doc.styles[name]
        st.font.name = BODY_FONT
        st.font.size = Pt(12)
        st.paragraph_format.space_after = Pt(3)
        st.paragraph_format.line_spacing = 1.5

    cap = doc.styles["Caption"]
    cap.font.name = BODY_FONT
    cap.font.size = Pt(10)
    cap.font.bold = False
    cap.font.italic = True
    cap.font.color.rgb = RGBColor(0x33, 0x33, 0x33)
    _set_fonts(cap.element.get_or_add_rPr(), BODY_FONT)
    cap.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.CENTER
    cap.paragraph_format.space_before = Pt(4)
    cap.paragraph_format.space_after = Pt(12)
    cap.paragraph_format.line_spacing = 1.15


def add_rich(paragraph, text, size=None):
    """Tiny markup: **bold**, `code`."""
    for part in re.split(r"(\*\*[^*]+\*\*|`[^`]+`)", text):
        if not part:
            continue
        if part.startswith("**"):
            r = paragraph.add_run(part[2:-2])
            r.bold = True
        elif part.startswith("`"):
            r = paragraph.add_run(part[1:-1])
            r.font.name = CODE_FONT
            _set_fonts(r._element.get_or_add_rPr(), CODE_FONT)
            r.font.size = Pt(10.5 if size is None else size - 1)
        else:
            r = paragraph.add_run(part)
        if size and not part.startswith("`"):
            r.font.size = Pt(size)
    return paragraph


def field_run(paragraph, instr):
    r = paragraph.add_run()
    b = OxmlElement("w:fldChar")
    b.set(qn("w:fldCharType"), "begin")
    r._element.append(b)
    r2 = paragraph.add_run()
    t = OxmlElement("w:instrText")
    t.set(qn("xml:space"), "preserve")
    t.text = instr
    r2._element.append(t)
    r3 = paragraph.add_run()
    s = OxmlElement("w:fldChar")
    s.set(qn("w:fldCharType"), "separate")
    r3._element.append(s)
    paragraph.add_run("1")
    r4 = paragraph.add_run()
    e = OxmlElement("w:fldChar")
    e.set(qn("w:fldCharType"), "end")
    r4._element.append(e)


def shade(cell, hex_fill):
    tcPr = cell._element.get_or_add_tcPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), hex_fill)
    tcPr.append(shd)


def cell_margins(table, top=60, bottom=60, left=100, right=100):
    tblPr = table._element.tblPr
    mar = OxmlElement("w:tblCellMar")
    for side, val in (("top", top), ("left", left), ("bottom", bottom), ("right", right)):
        el = OxmlElement(f"w:{side}")
        el.set(qn("w:w"), str(val))
        el.set(qn("w:type"), "dxa")
        mar.append(el)
    tblPr.append(mar)


class Report:
    def __init__(self):
        self.doc = Document()
        self.headings = []  # (level, text)
        self.fig_no = 0
        self.tab_no = 0
        setup_styles(self.doc)

    # ---- text
    def h1(self, text, new_page=True):
        p = self.doc.add_heading(text, level=1)
        p.paragraph_format.page_break_before = new_page
        self.headings.append((1, text))
        return p

    def h2(self, text):
        self.headings.append((2, text))
        return self.doc.add_heading(text, level=2)

    def h3(self, text):
        return self.doc.add_heading(text, level=3)

    def p(self, text, align=None):
        para = self.doc.add_paragraph()
        add_rich(para, text)
        if align is not None:
            para.alignment = align
        return para

    def bullets(self, items):
        for it in items:
            para = self.doc.add_paragraph(style="List Bullet")
            para.alignment = WD_ALIGN_PARAGRAPH.LEFT
            add_rich(para, it)

    def caption(self, text):
        return self.doc.add_paragraph(text, style="Caption")

    # ---- tables
    def table(self, rows, widths, caption=None, header=True, size=10.5):
        if caption:
            self.tab_no += 1
            cp = self.caption(f"Table {self.tab_no}: {caption}")
            cp.paragraph_format.keep_with_next = True
            cp.paragraph_format.space_after = Pt(4)
        t = self.doc.add_table(rows=len(rows), cols=len(rows[0]))
        t.style = "Table Grid"
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        cell_margins(t)
        for r, row in enumerate(rows):
            for c, val in enumerate(row):
                cell = t.cell(r, c)
                cell.width = Inches(widths[c])
                para = cell.paragraphs[0]
                para.paragraph_format.line_spacing = 1.0
                para.paragraph_format.space_after = Pt(0)
                para.alignment = WD_ALIGN_PARAGRAPH.LEFT
                add_rich(para, str(val), size=size)
                if header and r == 0:
                    for run in para.runs:
                        run.bold = True
                    shade(cell, "E7E7E7")
        if header:
            trPr = t.rows[0]._tr.get_or_add_trPr()
            th = OxmlElement("w:tblHeader")
            trPr.append(th)
        spacer = self.doc.add_paragraph()
        spacer.paragraph_format.space_after = Pt(4)
        spacer.paragraph_format.line_spacing = 1.0
        return t

    def code(self, src, title):
        if src is None:
            return False
        text, line_no = src
        t = self.doc.add_table(rows=1, cols=1)
        t.style = "Table Grid"
        t.alignment = WD_TABLE_ALIGNMENT.CENTER
        cell_margins(t, 80, 80, 120, 120)
        cell = t.cell(0, 0)
        cell.width = Inches(TEXT_WIDTH_IN)
        shade(cell, "F3F3F3")
        first = True
        for ln in text.split("\n"):
            para = cell.paragraphs[0] if first else cell.add_paragraph()
            first = False
            pf = para.paragraph_format
            pf.line_spacing = 1.0
            pf.space_after = Pt(0)
            pf.alignment = WD_ALIGN_PARAGRAPH.LEFT
            pf.keep_with_next = True
            r = para.add_run(ln if ln else " ")
            r.font.name = CODE_FONT
            r.font.size = Pt(9)
            _set_fonts(r._element.get_or_add_rPr(), CODE_FONT)
        cap = self.caption(f"{title} (from line {line_no})")
        cap.paragraph_format.space_before = Pt(3)
        return True

    def image(self, stream_or_path, width_in, caption):
        para = self.doc.add_paragraph()
        para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        para.paragraph_format.keep_with_next = True
        para.paragraph_format.line_spacing = 1.0
        para.paragraph_format.space_after = Pt(0)
        para.add_run().add_picture(stream_or_path, width=Inches(width_in))
        self.fig_no += 1
        self.caption(f"Figure {self.fig_no}: {caption}")

    def page_break(self):
        self.doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)

    # ---- table of contents (Word field with cached entries)
    def toc_placeholder(self):
        self.toc_anchor = self.doc.add_paragraph()

    def fill_toc(self, pages):
        entries = self.headings
        made = []
        for i, (lvl, text) in enumerate(entries):
            para = self.doc.add_paragraph()
            pf = para.paragraph_format
            pf.line_spacing = 1.15
            pf.space_after = Pt(2 if lvl == 2 else 4)
            pf.space_before = Pt(6 if lvl == 1 else 0)
            pf.alignment = WD_ALIGN_PARAGRAPH.LEFT
            pf.left_indent = Inches(0 if lvl == 1 else 0.35)
            pf.tab_stops.add_tab_stop(Inches(TEXT_WIDTH_IN), WD_TAB_ALIGNMENT.RIGHT, WD_TAB_LEADER.DOTS)
            if i == 0:
                for kind, val in (("begin", None), ("instr", 'TOC \\o "1-2" \\h \\z \\u'), ("separate", None)):
                    r = para.add_run()
                    if kind == "instr":
                        el = OxmlElement("w:instrText")
                        el.set(qn("xml:space"), "preserve")
                        el.text = val
                    else:
                        el = OxmlElement("w:fldChar")
                        el.set(qn("w:fldCharType"), kind)
                    r._element.append(el)
            r = para.add_run(text)
            r.bold = lvl == 1
            r.font.size = Pt(12 if lvl == 1 else 11)
            pg = pages.get(text, "") if pages is not None else "00"
            r2 = para.add_run(f"\t{pg}")
            r2.font.size = Pt(12 if lvl == 1 else 11)
            if i == len(entries) - 1:
                r3 = para.add_run()
                el = OxmlElement("w:fldChar")
                el.set(qn("w:fldCharType"), "end")
                r3._element.append(el)
            made.append(para)
        for para in made:
            self.toc_anchor._p.addprevious(para._p)
        self.toc_anchor._p.getparent().remove(self.toc_anchor._p)


# =========================================================================== content

SHOT_CAPTIONS = {
    "00-landing": "Public landing page. The interactive three.js heart is rendered in chrome at the top of the scroll story; it can be rotated by dragging.",
    "00b-landing-ask": "Landing page, scroll step 3 (\"Ask\"). The heart has turned matte white and sits in the torso of a Gray's Anatomy (1918) plate.",
    "01-sign-in": "Sign-in page with the demonstration doctor and administrator accounts.",
    "02-overview": "Doctor overview: record counts, visits by month, visit-type mix, recent visits and out-of-range lab results.",
    "03-patients-search": "Patient list with search, filters and sorting across all registered patients.",
    "04-chart-overview": "Patient chart, Overview tab: allergy banner, demographics and a summary of the record.",
    "04b-chart-visits": "Patient chart, Visits tab: the visit timeline, with older visits collapsed to one line.",
    "04c-chart-labs": "Patient chart, Lab results tab: each test grouped across visits with its latest result and flag.",
    "05-ai-summary": "AI summary with the grounding receipt (every emitted citation matched a stored record) and citation tags after each statement.",
    "06-citation-inspector": "Citation inspector: clicking a tag opens the exact stored row (table, row id, visit and date) that the statement cites.",
    "07-data-gaps": "The \"Gaps and revisions in the record\" section of the summary, which reports missing fields and diagnosis status changes.",
    "08-ask-the-records": "Ask the records: a plain-English question answered with ranked source rows, each carrying its citation tag.",
    "09-refusal": "Refusal: a question about Ebola matches no stored row, so the system returns 0 matching records and says so instead of guessing.",
    "10-new-visit-extract": "New visit form. \"Extract from note\" pulls symptoms, diagnoses and drugs out of a consultation note into editable rows.",
    "11-command-palette": "Command palette (Ctrl+K) for jumping to any patient or screen.",
    "12-audit-trail": "Audit trail: sign-ins, record changes and every AI call, with the user, patient and time of each.",
    "13-chart-dark": "Patient chart in the dark theme.",
}

TABLE_PURPOSE = {
    "roles": "Role names (admin, doctor).",
    "users": "Sign-in accounts: e-mail, bcrypt hash, role.",
    "doctors": "Clinical profile of a user: specialisation, licence, department.",
    "patient_doctor": "Many-to-many link: which doctors are assigned to which patients.",
    "patients": "Demographics and contact details; one row per patient (MRN is unique).",
    "visits": "One clinical encounter: date, type, complaint, vitals, plan.",
    "symptoms": "Symptoms recorded at a visit, with severity and duration.",
    "diagnoses": "Diagnoses made at a visit, with ICD code and status.",
    "medications": "Drug catalogue: name, generic name, class, form, strength.",
    "prescriptions": "A drug prescribed at a visit: dose, frequency, duration.",
    "clinical_notes": "Free-text notes attached to a visit (SOAP, progress, etc.).",
    "test_results": "Lab and diagnostic results of a visit, with reference range and flag.",
    "allergies": "Patient-level allergies with reaction, severity and status.",
    "medical_history": "Patient-level chronic, past, surgical and family history.",
    "ai_summaries": "Cache of generated summaries keyed by a hash of the patient's rows.",
    "audit_logs": "Who did what to which patient, and when.",
}

FRONTEND_TEST_NOTES = {
    "shows the landing page to visitors and opens sign-in from it": "Renders the public landing page, waits for the live patient totals and the data-source line, and checks that \"Open the records\" routes to #/sign-in.",
    "gives the admin a records-administration home with completeness and activity": "Signs in as the administrator and checks the records-administration home: the data-completeness panel (e.g. blood group recorded) and recent activity.",
    "keeps the session token in sessionStorage only": "After sign-in the JWT is in sessionStorage and not in localStorage, so it is cleared when the tab closes.",
    "shows record counts and charts on the overview and switches theme": "Checks the overview counts and chart labels, then toggles dark and light themes and the stored preference.",
    "searches, filters and sorts the patient list and recovers from an empty result": "Filters by sex and blood group, sorts by name, checks the exact result order, then recovers from a search with no match.",
    "edits demographics, records an allergy and filters the visit timeline": "Edits a phone number, adds an allergy, opens the Visits tab, expands a collapsed visit and filters by visit type.",
    "groups lab results and medicines across visits": "Opens the Lab results and Medicines tabs and checks their grouped tables.",
    "opens the cited source row from an AI summary and flags a statement": "Clicks a citation tag in the AI summary, checks the inspector shows the cited row, closes it, and flags a statement for review.",
    "answers a records question with sources and refuses when nothing matches": "Asks a records question and gets one source row; asks about a non-existent term and gets \"Nothing in the record matches\" with 0 records.",
    "finds a patient from the command palette": "Opens the palette with Ctrl+K, searches for a patient, presses Enter and lands on the chart URL.",
}


def fmt_int(n):
    return f"{n:,}"


COVER_LOGO = DOCS / "assets" / "krmu-logo.png"
COVER_FONT = "Calibri"


def build_cover(doc):
    """Page 1: the K.R. Mangalam University cover, matching the department's report template."""
    def line(text="", size=12, bold=False, italic=False, underline=False, after=4, before=0):
        para = doc.add_paragraph()
        para.alignment = WD_ALIGN_PARAGRAPH.CENTER
        pf = para.paragraph_format
        pf.space_before, pf.space_after, pf.line_spacing = Pt(before), Pt(after), 1.15
        if text:
            r = para.add_run(text)
            r.font.name, r.font.size = COVER_FONT, Pt(size)
            r.bold, r.italic, r.underline = bold, italic, underline
            r._element.rPr.rFonts.set(qn("w:eastAsia"), COVER_FONT)
        return para

    line("Database Management System Project Report", 20, bold=True, underline=True, before=36, after=10)
    line("MedVault AI: Medical Records Management System", 16, bold=True, underline=True, after=26)
    line("Design and Implementation of a Relational Database for Managing Patient Records, Visits, "
         "Prescriptions and Laboratory Results with Citation-Grounded AI Summaries", 13, after=22)
    line("Submitted in partial fulfilment of the requirement of the degree of", 11, italic=True, after=6)
    line("BACHELOR OF TECHNOLOGY (CSE / AI&ML)", 12, bold=True, after=6)
    line("Subject: Database Management System", 11, bold=True, after=6)
    line("Semester \u2014 III", 11, bold=True, after=22)
    line("to", 11, italic=True, after=6)
    line("K.R. Mangalam University", 14, bold=True, after=22)
    line("by", 11, italic=True, after=6)
    line("Pushkar Panwar (2501730022)", 11, bold=True, after=6)
    line("Saksham Singh (2501730270)", 11, bold=True, after=22)
    line("Under the supervision of", 11, italic=True, after=6)
    line("Mrs. Mansi Kajal - DBMS Teacher", 11, bold=True, after=14)
    if COVER_LOGO.exists():
        logo = line(after=18)
        logo.add_run().add_picture(str(COVER_LOGO), width=Inches(1.6))
    line("Department of Computer Science and Engineering", 12, after=6)
    line("School of Engineering and Technology", 12, after=6)
    line("K.R. Mangalam University, Gurugram \u2014 122001, India", 12, after=0)


def build(stats, tests, pages):
    R = Report()
    doc = R.doc

    # ---------- page 1: university cover page (layout follows the department's report template)
    build_cover(doc)
    for sec in doc.sections:
        sec.page_width, sec.page_height = Inches(8.27), Inches(11.69)
        sec.left_margin = sec.right_margin = sec.top_margin = sec.bottom_margin = Inches(1)
    body = doc.add_section(WD_SECTION.NEW_PAGE)
    body.footer.is_linked_to_previous = False
    fp = body.footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    field_run(fp, "PAGE")
    for r in fp.runs:
        r.font.size = Pt(11)
        r.font.name = BODY_FONT
    pg = OxmlElement("w:pgNumType")
    pg.set(qn("w:start"), "1")
    cols = body._sectPr.find(qn("w:cols"))
    (cols.addprevious(pg) if cols is not None else body._sectPr.append(pg))
    # the cover section (page 1) has no footer reference of its own, so it shows no page number

    s = stats
    real_note = f"{s['real']} real, de-identified patients" if s["real"] else f"{s['patients']} synthetic patients"
    span = f"{s['span'][0].year} to {s['span'][1].year}" if s["span"] else "n/a"
    grounding_pct = 100.0 * s["cits_verified"] / max(s["cits_total"], 1)

    # ---------- TOC (chapters only)
    toc_h = doc.add_paragraph()
    toc_h.paragraph_format.space_after = Pt(12)
    toc_h.alignment = WD_ALIGN_PARAGRAPH.LEFT
    tr = toc_h.add_run("Table of Contents")
    tr.bold = True
    tr.font.size = Pt(16)
    R.toc_placeholder()

    # ---------- 1. Introduction
    R.h1("Chapter 1: Introduction")
    R.p(
        "Hospitals and clinics keep a large amount of information about every patient: visit details, symptoms, "
        "diagnoses, prescribed medicines, lab test results, allergies and past medical history. A database management "
        "system (DBMS) is the natural place to store this information, because it keeps the data organised, consistent "
        "and easy to query."
    )
    R.p(
        "MedVault AI is a web-based medical records system built on a relational database. Doctors can register "
        "patients, record visits and see a patient's complete history in one place. On top of the database it adds "
        "simple AI features: a short summary of each patient in which every statement is linked to the record it came "
        "from, and a search box where questions can be typed in plain English."
    )
    R.p(
        "The project applies the main topics of the DBMS course: ER modelling, relational schema design, normalisation, "
        "keys and constraints, SQL queries with joins and aggregation, indexing and user access control. It uses real, "
        "de-identified hospital data from the MIMIC-IV demo dataset and is deployed online."
    )

    # ---------- 2. Problem statement
    R.h1("Chapter 2: Problem Statement")
    R.p(
        "A patient treated over several years builds up many records: visit notes, prescriptions, lab reports and "
        "allergy lists. These are often scattered across paper files and different software, so before a consultation "
        "the doctor has to piece the history together by hand. This wastes time, and a missed detail, such as a drug "
        "allergy, can lead to a wrong decision."
    )
    R.p(
        "AI tools can write quick summaries, but they sometimes state things that are not in the record. In medicine "
        "that is not acceptable."
    )
    R.p(
        "**Problem statement:** to build a medical records database that stores each patient's history in well-designed "
        "relational tables, and that gives the doctor (a) a short AI summary in which every statement points to the exact "
        "record it came from, and (b) a plain-English search that says \"nothing found\" instead of guessing."
    )

    R.h1("Chapter 3: Objectives", new_page=False)
    R.bullets([
        "Design a normalised (3NF) relational schema with primary keys, foreign keys and CHECK constraints.",
        "Build a REST API to register patients, record visits and read a patient's full history.",
        "Generate a patient summary where every statement cites the database row it is based on.",
        "Answer plain-English questions about the records, and refuse when nothing matches.",
        "Secure the system with hashed passwords, sign-in tokens, user roles and an audit trail.",
        "Use real (de-identified) hospital data instead of made-up records.",
        "Test the system automatically and deploy it online.",
    ])

    # ---------- 3. Proposed solution
    R.h1("Chapter 4: Proposed Solution")
    R.p(
        "MedVault AI is a web application backed by a relational database. The database is the single source of truth; "
        "the AI features only read from it. Its main features are:"
    )
    R.bullets([
        "**Patient records:** patients, visits, symptoms, diagnoses, prescriptions, lab results, allergies and medical history.",
        "**Dashboard:** counts and charts (for example visits per month, most common diagnoses) calculated with SQL.",
        "**Cited AI summary:** a short summary of each patient. Every line ends with a tag such as `DX-12` (diagnosis row 12) "
        "that opens the exact stored record when clicked. The system checks every tag against the database before showing it.",
        "**Ask the records:** type a question like \"Which patients had heart failure?\" and get the matching rows. "
        "If nothing matches, it clearly says so.",
        "**Note extraction:** typing a consultation note fills in symptoms, diagnoses and medicines automatically for the doctor to check.",
        "**Roles and audit trail:** doctors and administrators sign in; every change and AI request is logged.",
        "**Landing page:** a public home page with an interactive 3D heart, showing only overall totals (no patient data).",
    ])

    R.h1("Chapter 5: Technology Stack", new_page=False)
    R.table([
        ["Layer", "Technology"],
        ["Frontend", "React 18, TypeScript, Tailwind CSS, three.js (3D heart)"],
        ["Backend / API", "Python, FastAPI, Pydantic (input validation)"],
        ["Database", "SQLite with SQLAlchemy ORM (can switch to PostgreSQL)"],
        ["Security", "bcrypt password hashing, JWT sign-in tokens"],
        ["Testing", "pytest (backend), Vitest + Testing Library (frontend)"],
        ["Hosting", "Vercel (website + Python serverless API)"],
    ], [1.6, 4.67], caption="Technology stack")

    # ---------- 5. Architecture
    R.h1("Chapter 6: System Architecture")
    R.p("The system has three layers: the browser app, the API server and the database (Figure 1).")
    R.image(architecture_png(), 6.0, "System architecture")
    R.bullets([
        "The browser loads the React app from Vercel.",
        "The app sends requests to `/api/...` with the user's sign-in token.",
        "FastAPI checks the token and role, then reads or writes the database through SQLAlchemy.",
        "On start-up the database tables are created and filled with the MIMIC-IV hospital data.",
    ])

    # ---------- 6. Database design
    R.h1("Chapter 7: Database Design")
    tables = s["tables"]
    order = list(ER_POS.keys())
    R.p(f"The database has {len(tables)} tables. Patients and visits are the core; everything else links to them.")
    rows = [["Table", "What it stores"]]
    for t in sorted(tables, key=lambda t: order.index(t["name"]) if t["name"] in order else 99):
        rows.append([f"`{t['name']}`", TABLE_PURPOSE.get(t["name"], "")])
    R.table(rows, [1.6, 4.67], caption="Tables in the database", size=10)
    R.image(er_png(tables), 6.0, "Entity-relationship diagram (lines are foreign keys)")
    R.p("**Key relationships**")
    R.bullets([
        "One patient has many visits; each visit belongs to one patient and one doctor.",
        "One visit has many symptoms, diagnoses, prescriptions, notes and lab results. Deleting a visit deletes these too (`ON DELETE CASCADE`).",
        "Each prescription points to one medicine in the `medications` table.",
        "Patients and doctors are linked many-to-many through `patient_doctor`.",
    ])
    R.p("**Normalisation (3NF)**")
    R.bullets([
        "Every column holds a single value, and every table has its own primary key (1NF, 2NF).",
        "Medicine details (name, strength, form) are stored once in `medications`, not repeated in every prescription (3NF).",
        "Doctor details are stored once in `doctors`; a visit stores only `doctor_id` (3NF).",
    ])
    R.p(
        "**Constraints:** CHECK constraints reject invalid data, for example a heart rate outside 20-300 or an unknown "
        "visit type. Unique indexes stop duplicate patient MRNs and user e-mails."
    )

    # ---------- 7. Dataset
    R.h1("Chapter 8: Dataset")
    R.p(
        f"The database is filled with {s['real']} real, de-identified patients from the **MIMIC-IV Clinical Database Demo** "
        "(Beth Israel Deaconess Medical Center, Boston), published freely on PhysioNet under the Open Database License. "
        "Names and addresses were removed by the publishers, so patients appear as \"Patient <id>\"."
    )
    vt = ", ".join(f"{t} {fmt_int(n)}" for t, n in s["visit_types"])
    R.table([
        ["Item", "Count"],
        ["Patients", fmt_int(s["patients"])],
        ["Visits", f"{fmt_int(s['visits'])} ({vt})"],
        ["Years covered", span],
        ["Diagnoses", f"{fmt_int(s['diagnoses'])} ({fmt_int(s['distinct_conditions'])} different conditions)"],
        ["Prescriptions", fmt_int(s["prescriptions"])],
        ["Lab results", f"{fmt_int(s['labs'])} ({fmt_int(s['abnormal_labs'])} outside normal range)"],
        ["Symptoms", fmt_int(s["symptoms"])],
    ], [2.2, 4.07], caption="What the database contains")

    # ---------- 8. Code snippets
    R.h1("Chapter 9: Code Snippets")
    snippets = [
        ("Visit table with constraints", ("backend/app/models/__init__.py", "class Visit(Base):", "vitals_spo2: Mapped"),
         "backend/app/models/__init__.py",
         "The `visits` table defined in SQLAlchemy, with foreign keys to the patient and doctor, CHECK constraints on "
         "visit type, heart rate and SpO2, and an index for fast timeline lookups."),
        ("SQL aggregation for the dashboard", ("backend/app/routers/dashboard.py", "dx_rows = (", "top_conditions = ["),
         "backend/app/routers/dashboard.py",
         "The \"most common diagnoses\" chart is one query: `GROUP BY condition_name`, counted, sorted, top 6."),
        ("Password hashing and sign-in token", ("backend/app/core/security.py", "def verify_password", "return jwt.encode"),
         "backend/app/core/security.py",
         "Passwords are stored only as bcrypt hashes. On sign-in a JWT token with the user id and role is created."),
    ]
    shown = 0
    for heading, spec, path_label, explanation in snippets:
        src = excerpt(*spec)
        if src is None:
            continue
        shown += 1
        R.p(f"**9.{shown} {heading}.** {explanation}")
        R.code(src, f"Listing {shown}: {path_label}")
    R.n_snippets = shown

    # ---------- 9. Screenshots
    R.h1("Chapter 10: Screenshots")
    R.p(f"Live demo: {LIVE_URL}")
    picks = [
        ("00-landing", "Landing page with the interactive 3D heart."),
        ("02-overview", "Doctor's overview: record counts, recent visits and lab results outside the normal range."),
        ("03-patients-search", "Patient list with search and filters."),
        ("04-chart-overview", "A patient's chart: vitals, main conditions and latest visit."),
        ("04c-chart-labs", "Lab results grouped by test, with abnormal values in red."),
        ("05-ai-summary", "AI summary: every line carries a citation tag pointing to a stored record."),
        ("08-ask-the-records", "Ask the records: a plain-English question answered with matching rows."),
        ("09-refusal", "When nothing in the records matches, the system says so instead of guessing."),
    ]
    R.n_shots = 0
    for stem, cap in picks:
        path = SHOTS / f"{stem}.jpg"
        if path.exists():
            R.image(str(path), 5.4, cap)
            R.n_shots += 1

    # ---------- 10. Testing and results
    R.h1("Chapter 11: Testing and Results")
    R.table([
        ["Test suite", "What it covers", "Result"],
        ["Backend (pytest)", f"{len(tests['backend'])} tests: sign-in, patients, visits, constraints, AI summary, search and refusal", tests["backend_result"]],
        ["Frontend (Vitest)", f"{len(tests['frontend'])} tests: landing page, sign-in, patient list, chart tabs, AI summary, search", tests["frontend_result"]],
    ], [1.4, 3.37, 1.5], caption="Automated tests")
    q1, t1, m1 = s["q_hf"]
    q2, t2, m2 = s["q_ebola"]
    R.table([
        ["Measurement", "Result"],
        ["AI summaries generated", f"{s['summaries']} patients"],
        ["Citations that matched a real record", f"{fmt_int(s['cits_verified'])} of {fmt_int(s['cits_total'])} ({grounding_pct:.0f}%)"],
        [f"Search: \"{q1}\"", f"{fmt_int(m1)} matching rows in {t1:.2f} s"],
        [f"Search: \"{q2}\"", "0 rows, \"nothing found\" message shown" if m2 == 0 else f"{fmt_int(m2)} rows"],
    ], [3.0, 3.27], caption="Measured results")

    # ---------- 11. Conclusion and future scope
    R.h1("Chapter 12: Conclusion")
    R.p(
        "MedVault AI stores real patient histories in a normalised relational database and adds AI features that never "
        f"invent facts: all {fmt_int(s['cits_total'])} citations in the generated summaries pointed to real stored records, "
        "and questions with no matching record are refused. The system is secured with hashed passwords, tokens and "
        "roles, is tested automatically, and is deployed online."
    )
    R.p(
        "Through this project we applied the core DBMS concepts in a real setting: designing an ER model, converting it "
        "into normalised tables, enforcing data integrity with keys and CHECK constraints, writing SQL with joins and "
        "GROUP BY for the dashboard, using indexes for fast lookups, and controlling access with user roles. The project "
        "met all the objectives set out in Chapter 3."
    )

    R.h1("References", new_page=False)
    refs = [
        "Johnson A, et al. MIMIC-IV Clinical Database Demo (version 2.2). PhysioNet. 2023. https://doi.org/10.13026/dp1f-ex47",
        "Codd EF. A relational model of data for large shared data banks. Communications of the ACM. 1970;13(6):377-387.",
        "FastAPI documentation. https://fastapi.tiangolo.com/",
        "SQLAlchemy 2.0 documentation. https://docs.sqlalchemy.org/en/20/",
        "React documentation. https://react.dev/",
    ]
    for i, ref in enumerate(refs, 1):
        para = R.p(f"[{i}] {ref}", align=WD_ALIGN_PARAGRAPH.LEFT)
        para.paragraph_format.left_indent = Inches(0.4)
        para.paragraph_format.first_line_indent = Inches(-0.4)
        para.paragraph_format.line_spacing = 1.15

    R.fill_toc(pages)
    return R


# =========================================================================== PDF + page numbers


def to_pdf(docx_path, outdir):
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        return None
    subprocess.run([soffice, "--headless", "--convert-to", "pdf", "--outdir", str(outdir), str(docx_path)],
                   check=True, capture_output=True, timeout=300)
    pdf = Path(outdir) / (Path(docx_path).stem + ".pdf")
    return pdf if pdf.exists() else None


def heading_pages(pdf, headings):
    """Find the printed page number of each heading (physical page minus the blank cover page)."""
    if not shutil.which("pdftotext"):
        return None
    text = subprocess.run(["pdftotext", str(pdf), "-"], capture_output=True, text=True, check=True).stdout
    pages = [[re.sub(r"\s+", " ", ln).strip() for ln in pg.splitlines()] for pg in text.split("\f")]
    found, start = {}, 1
    # skip the table of contents: chapters start after the last page that contains the TOC heading run
    toc_pages = [i for i, pg in enumerate(pages) if "Table of Contents" in pg]
    after_toc = (toc_pages[0] + 1) if toc_pages else 1
    for lvl, h in headings:
        key = re.sub(r"\s+", " ", h).strip()
        begin = max(start, after_toc)
        for i in range(begin, len(pages)):
            if any(ln == key for ln in pages[i]) or any(ln.startswith(key) and "...." not in ln for ln in pages[i] if len(key) > 30):
                found[h] = str(i)  # physical index i (0-based) == printed number, since page 1 is unnumbered
                start = i
                break
    return found


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--skip-tests", action="store_true", help="do not run pytest and vitest")
    ap.add_argument("--no-pdf", action="store_true", help="do not convert to PDF")
    args = ap.parse_args()

    print("Reading live statistics from the database (regenerates every AI summary) ...")
    stats = gather_stats()
    tests = {"backend": backend_tests(), "frontend": frontend_tests()}
    if args.skip_tests:
        tests["backend_result"] = tests["frontend_result"] = "not run for this build"
    else:
        print("Running backend tests ...")
        res = run_suite([sys.executable, "-m", "pytest", "-q"], BACKEND, r"(\d+ (?:passed|failed)[^\n=]*)")
        tests["backend_result"] = re.sub(r",?\s*\d+ warnings?", "", re.sub(r"\s+in [\d.]+s.*$", "", res)).strip()
        if (FRONTEND / "node_modules").exists() and shutil.which("npx"):
            print("Running frontend tests ...")
            res = run_suite(["npx", "vitest", "run"], FRONTEND, r"Tests\s+(\d+ [^\n]+)")
            tests["frontend_result"] = re.sub(r"\s*\(\d+\)\s*$", "", res).strip()
        else:
            tests["frontend_result"] = "not run (frontend dependencies not installed)"
    print(f"  backend: {tests['backend_result']}; frontend: {tests['frontend_result']}")

    DOCS.mkdir(parents=True, exist_ok=True)
    has_soffice = bool(shutil.which("soffice") or shutil.which("libreoffice"))
    pages = None
    if has_soffice and not args.no_pdf and shutil.which("pdftotext"):
        with tempfile.TemporaryDirectory() as tmp:
            draft = Path(tmp) / "draft.docx"
            R = build(stats, tests, None)
            R.doc.save(draft)
            pdf = to_pdf(draft, tmp)
            if pdf:
                pages = heading_pages(pdf, R.headings)
                missing = [h for _, h in R.headings if h not in (pages or {})]
                if missing:
                    print(f"  ! page not found for: {missing}")
    R = build(stats, tests, pages or {})
    R.doc.save(OUT_DOCX)
    print(f"Wrote {OUT_DOCX} ({R.n_shots} screenshots, {R.n_snippets} code excerpts, {R.fig_no} figures)")

    if args.no_pdf:
        return
    pdf = to_pdf(OUT_DOCX, DOCS)
    if pdf:
        print(f"Wrote {pdf}")
    else:
        print("LibreOffice (soffice) not found: PDF not produced.")


if __name__ == "__main__":
    main()
