import os
import re
import json
import sqlite3
import uuid
from datetime import datetime, date
from pathlib import Path
from io import BytesIO

import pytesseract
from PIL import Image, ImageOps, ImageEnhance, ImageFilter, ImageStat
from flask import Flask, render_template, request, redirect, url_for, flash, send_file, abort
from werkzeug.utils import secure_filename
from reportlab.lib.pagesizes import A4
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet

BASE_DIR = Path(__file__).resolve().parent
UPLOAD_DIR = BASE_DIR / "uploads"
DB_PATH = BASE_DIR / "documentguard.db"
UPLOAD_DIR.mkdir(exist_ok=True)

app = Flask(__name__)
app.secret_key = os.environ.get("DOCUMENTGUARD_SECRET", "demo-only-change-this")
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024

ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg"}
DATE_PATTERN = r"\b\d{1,4}[-/]\d{1,2}[-/]\d{1,4}\b"

# Optional: set TESSERACT_CMD as an environment variable if Tesseract
# is not available on PATH.
tesseract_cmd = os.environ.get("TESSERACT_CMD", r"C:\Program Files\Tesseract-OCR\tesseract.exe")
if tesseract_cmd:
    pytesseract.pytesseract.tesseract_cmd = tesseract_cmd


def db():
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def init_db():
    with db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS screenings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                filename TEXT NOT NULL,
                original_name TEXT NOT NULL,
                created_at TEXT NOT NULL,
                extracted_text TEXT,
                fields_json TEXT NOT NULL,
                validation_json TEXT NOT NULL,
                image_json TEXT NOT NULL,
                anomaly_json TEXT NOT NULL,
                score INTEGER NOT NULL,
                level TEXT NOT NULL,
                status TEXT NOT NULL
            )
        """)
        con.commit()


def allowed_file(name):
    return "." in name and name.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def ocr_image(image):
    """Run OCR on a few safe preprocessing variants and keep the richest result."""
    gray = ImageOps.grayscale(image)
    enlarged = gray.resize((gray.width * 2, gray.height * 2))
    enhanced = ImageOps.autocontrast(enlarged)
    enhanced = ImageEnhance.Sharpness(enhanced).enhance(1.5)
    threshold = enhanced.point(lambda p: 255 if p > 155 else 0)

    variants = [image.convert("RGB"), enhanced, threshold]
    best_text = ""
    best_score = -1

    for variant in variants:
        for psm in (6, 11):
            try:
                text = pytesseract.image_to_string(variant, config=f"--psm {psm}")
            except pytesseract.TesseractNotFoundError:
                return "", "Tesseract was not found. Install Tesseract OCR and configure its path."
            except Exception:
                continue

            lower = text.lower()
            score = sum(12 for term in ("name", "id", "date of birth", "issue date", "expiry date") if term in lower)
            score += 8 * len(re.findall(DATE_PATTERN, text))
            score += min(100, sum(ch.isalnum() for ch in text)) / 10
            if score > best_score:
                best_score, best_text = score, text

    return best_text.strip(), None


def extract_fields(text):
    fields = {
        "Name": "Not available",
        "ID Number": "Not available",
        "Date of Birth": "Not available",
        "Issue Date": "Not available",
        "Expiry Date": "Not available",
    }

    # Clean OCR text line by line
    lines = [
        re.sub(r"\s+", " ", line).strip()
        for line in text.splitlines()
        if line.strip()
    ]

    # Extract name using its label
    for i, line in enumerate(lines):
        match = re.search(
            r"\bname\b\s*[:\-]?\s*(.+)",
            line,
            re.I
        )

        if match:
            candidate = match.group(1).strip(" :-|_~")
            # Remove any following field labels
            candidate = re.split(
                r"\b(?:document\s*id|id\s*(?:number|no)|date\s*of\s*birth|dob|issue\s*date|expiry\s*date|country)\b",
                candidate,
                flags=re.I
            )[0].strip(" :-|")

            if re.fullmatch(r"[A-Za-z][A-Za-z .'-]{1,49}", candidate):
                fields["Name"] = candidate
                break

        # Handle name and value on separate lines
        if re.fullmatch(r"name\s*[:\-]?", line, re.I):
            if i + 1 < len(lines):
                candidate = lines[i + 1].strip(" :-|_~")

                if re.fullmatch(r"[A-Za-z][A-Za-z .'-]{1,49}", candidate):
                    fields["Name"] = candidate
                    break

    # Extract fictional document ID
    id_match = re.search(
        r"\b(?:DG-[A-Z0-9]+-[A-Z0-9]+|[A-Z]{1,4}[- ]?\d{2,4}[- ]?[A-Z0-9]{2,8})\b",
        text,
        re.I
    )

    if id_match:
        fields["ID Number"] = re.sub(
            r"\s+", "", id_match.group(0)
        ).upper()

    # Extract labelled dates
    labels = {
        "Date of Birth": r"(?:date\s*of\s*birth|birth\s*date|dob)",
        "Issue Date": r"(?:issue\s*date|date\s*of\s*issue)",
        "Expiry Date": r"(?:expiry\s*date|expiration\s*date|valid\s*until)"
    }

    for field, label in labels.items():
        match = re.search(
            label + r"\s*[:\-]?\s*(" + DATE_PATTERN + r")",
            text,
            re.I
        )

        if match:
            fields[field] = match.group(1)

    # Fallback: use date order only for missing fields
    dates = re.findall(DATE_PATTERN, text)

    for field, value in zip(
        ("Date of Birth", "Issue Date", "Expiry Date"),
        dates[:3]
    ):
        if fields[field] == "Not available":
            fields[field] = value

    return fields



def parse_date(value):
    for fmt in ("%d-%m-%Y", "%d/%m/%Y", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(value, fmt).date()
        except (ValueError, TypeError):
            pass
    return None


def validate_fields(fields):
    issues = []
    for key, value in fields.items():
        if value == "Not available":
            issues.append(f"{key} is missing.")

    dob = parse_date(fields["Date of Birth"])
    issued = parse_date(fields["Issue Date"])
    expiry = parse_date(fields["Expiry Date"])
    today = date.today()

    for key in ("Date of Birth", "Issue Date", "Expiry Date"):
        value = fields[key]
        if value != "Not available" and parse_date(value) is None:
            issues.append(f"{key} has an invalid date format.")

    if dob and dob > today:
        issues.append("Date of Birth is in the future.")
    if dob and issued and dob > issued:
        issues.append("Date of Birth is later than Issue Date.")
    if issued and expiry and issued > expiry:
        issues.append("Issue Date is later than Expiry Date.")
    if expiry and expiry < today:
        issues.append("Document expiry date has passed.")

    # This is only a demo format check, not an issuer/database verification.
    id_value = fields["ID Number"]
    if id_value != "Not available" and not re.fullmatch(r"[A-Z0-9-]{5,24}", id_value):
        issues.append("ID number contains an unexpected format.")

    return issues


def analyze_image_quality(image):
    findings = []
    width, height = image.size
    if width < 600 or height < 400:
        findings.append("Image resolution is low; text may be difficult to inspect.")

    gray = ImageOps.grayscale(image)
    stats = ImageStat.Stat(gray)
    if stats.stddev[0] < 25:
        findings.append("Low overall image contrast detected.")

    edge_mean = ImageStat.Stat(gray.filter(ImageFilter.FIND_EDGES)).mean[0]
    if edge_mean < 5:
        findings.append("Low edge detail detected; image may be blurred.")

    return findings


def analyze_visual_anomalies(image):
    """Experimental regional brightness/texture heuristic; not a forgery detector."""
    findings = []
    gray = ImageOps.grayscale(image)
    width, height = gray.size
    if width < 8 or height < 8:
        return findings

    rows = cols = 4
    regions = []
    for r in range(rows):
        for c in range(cols):
            left = c * width // cols
            right = (c + 1) * width // cols
            top = r * height // rows
            bottom = (r + 1) * height // rows
            stats = ImageStat.Stat(gray.crop((left, top, right, bottom)))
            regions.append((stats.mean[0], stats.stddev[0]))

    unusual = 0
    for r in range(rows):
        for c in range(cols):
            idx = r * cols + c
            neighbours = []
            if c:
                neighbours.append(regions[idx - 1])
            if c < cols - 1:
                neighbours.append(regions[idx + 1])
            if r:
                neighbours.append(regions[idx - cols])
            if r < rows - 1:
                neighbours.append(regions[idx + cols])
            current = regions[idx]
            if any(abs(current[0] - n[0]) > 55 and abs(current[1] - n[1]) > 25 for n in neighbours):
                unusual += 1

    if unusual >= 3:
        findings.append("Unusual regional brightness/texture differences detected; manual review recommended.")
    return findings


def calculate_risk(validation, image_findings, anomaly_findings):
    # A transparent rule-based review-priority score, not a probability.
    score = min(100, len(validation) * 20 + len(image_findings) * 10 + len(anomaly_findings) * 15)
    level = "Low" if score == 0 else ("Moderate" if score <= 30 else "High")
    status = "No basic issues detected" if score == 0 else "Needs Manual Review"
    return score, level, status


def save_record(filename, original_name, text, fields, validation, image_findings, anomaly_findings, score, level, status):
    with db() as con:
        cur = con.execute("""
            INSERT INTO screenings
            (filename, original_name, created_at, extracted_text, fields_json,
             validation_json, image_json, anomaly_json, score, level, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            filename, original_name, datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            text, json.dumps(fields), json.dumps(validation),
            json.dumps(image_findings), json.dumps(anomaly_findings),
            score, level, status
        ))
        con.commit()
        return cur.lastrowid


def get_record(record_id):
    with db() as con:
        row = con.execute("SELECT * FROM screenings WHERE id=?", (record_id,)).fetchone()
    if not row:
        return None
    record = dict(row)
    for key in ("fields_json", "validation_json", "image_json", "anomaly_json"):
        record[key.replace("_json", "")] = json.loads(record.pop(key))
    return record


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/dashboard")
def dashboard():
    with db() as con:
        records = con.execute("SELECT * FROM screenings ORDER BY id DESC").fetchall()
    total = len(records)
    review = sum(1 for r in records if r["status"] != "No basic issues detected")
    clear = total - review
    return render_template("dashboard.html", records=records[:6], total=total, review=review, clear=clear)


@app.route("/upload", methods=["GET", "POST"])
def upload():
    if request.method == "GET":
        return render_template("upload.html")

    file = request.files.get("document")
    if not file or not file.filename:
        flash("Choose an image first.")
        return redirect(url_for("upload"))
    if not allowed_file(file.filename):
        flash("Please upload a PNG, JPG or JPEG image.")
        return redirect(url_for("upload"))

    data = file.read()
    if len(data) > 5 * 1024 * 1024:
        flash("File must be 5 MB or smaller.")
        return redirect(url_for("upload"))

    try:
        image = Image.open(BytesIO(data))
        image.verify()
        image = Image.open(BytesIO(data)).convert("RGB")
    except Exception:
        flash("The selected file is not a readable image.")
        return redirect(url_for("upload"))

    original_name = secure_filename(file.filename) or "uploaded-image"
    filename = f"{uuid.uuid4().hex}_{original_name}"
    image.save(UPLOAD_DIR / filename, format="JPEG", quality=92)

    text, ocr_warning = ocr_image(image)
    fields = extract_fields(text)
    validation = validate_fields(fields)
    image_findings = analyze_image_quality(image)
    anomaly_findings = analyze_visual_anomalies(image)
    if ocr_warning:
        validation.append(ocr_warning)

    score, level, status = calculate_risk(validation, image_findings, anomaly_findings)
    record_id = save_record(filename, original_name, text, fields, validation,
                            image_findings, anomaly_findings, score, level, status)
    return redirect(url_for("result", record_id=record_id))


@app.route("/result/<int:record_id>")
def result(record_id):
    record = get_record(record_id)
    if not record:
        abort(404)
    all_issues = record["validation"] + record["image"] + record["anomaly"]
    breakdown = {
        "validation": min(100, len(record["validation"]) * 20),
        "image": min(100, len(record["image"]) * 10),
        "anomaly": min(100, len(record["anomaly"]) * 15)
    }
    return render_template("result.html", record=record, all_issues=all_issues, breakdown=breakdown)


@app.route("/history")
def history():
    with db() as con:
        records = con.execute("SELECT * FROM screenings ORDER BY id DESC").fetchall()
    return render_template("history.html", records=records)


@app.route("/report/<int:record_id>")
def download_report(record_id):
    record = get_record(record_id)
    if not record:
        abort(404)

    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=40, leftMargin=40)
    styles = getSampleStyleSheet()
    story = [
        Paragraph("DocumentGuard - Screening Report", styles["Title"]),
        Spacer(1, 14),
        Paragraph("This report contains preliminary automated screening results.", styles["Normal"]),
        Spacer(1, 14)
    ]

    rows = [["Field", "Extracted value"]]
    rows.extend([[k, str(v)] for k, v in record["fields"].items()])
    rows.extend([
        ["Screening status", record["status"]],
        ["Review-priority score", f'{record["score"]}/100'],
        ["Risk band", record["level"]],
        ["Date", record["created_at"]]
    ])
    table = Table(rows, colWidths=[150, 330])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1e3a8a")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.grey),
        ("PADDING", (0, 0), (-1, -1), 7),
        ("VALIGN", (0, 0), (-1, -1), "TOP")
    ]))
    story.extend([table, Spacer(1, 16), Paragraph("Findings", styles["Heading2"])])

    findings = record["validation"] + record["image"] + record["anomaly"]
    if findings:
        for item in findings:
            story.append(Paragraph("• " + item, styles["BodyText"]))
            story.append(Spacer(1, 5))
    else:
        story.append(Paragraph("No issues were found by the implemented checks.", styles["BodyText"]))

    story.extend([
        Spacer(1, 18),
        Paragraph(
            "<b>Important:</b> This is a demonstration screening tool. "
            "OCR, date rules and image heuristics cannot establish whether a document is genuine. "
            "A low score is not proof of authenticity, and a high score is not proof of forgery. "
            "Verify documents through the issuing authority and trained manual review.",
            styles["BodyText"]
        )
    ])
    doc.build(story)
    buffer.seek(0)
    return send_file(buffer, as_attachment=True,
                     download_name=f"DocumentGuard_Report_{record_id}.pdf",
                     mimetype="application/pdf")


@app.errorhandler(413)
def too_large(_error):
    flash("File is too large. Maximum size is 5 MB.")
    return redirect(url_for("upload"))


if __name__ == "__main__":
    init_db()
    app.run(debug=True)
