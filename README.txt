DOCUMENTGUARD - ONE-HOUR ACADEMIC PROTOTYPE

IMPORTANT SCOPE
This is a demonstration screening prototype, not a genuine identity-verification system.
It extracts visible text with OCR, checks selected fields and dates, and runs basic
image-quality and experimental regional-anomaly heuristics. It cannot prove forgery
or authenticity. Use fictional sample documents only.

1. EXTRACT THE ZIP
Extract DocumentGuard_OneHour.zip to a folder, for example:
C:\Users\YourName\Documents\DocumentGuard_OneHour

2. OPEN THE FOLDER IN VS CODE

3. INSTALL PYTHON PACKAGES
Open the VS Code terminal in this folder and run:
    python -m pip install -r requirements.txt

4. INSTALL TESSERACT OCR
Install Tesseract OCR for Windows. Common executable path:
    C:\Program Files\Tesseract-OCR\tesseract.exe

If Tesseract is installed at that path, open app.py and the default pytesseract
configuration should work if Tesseract is on PATH. If not, set this in PowerShell
before starting Flask:
    $env:TESSERACT_CMD="C:\Program Files\Tesseract-OCR\tesseract.exe"

5. START THE APP
    python app.py

6. OPEN IN YOUR BROWSER
    http://127.0.0.1:5000

7. TEST
Use a fictional identity-card image with sample data. Check the extracted fields,
validation findings, image findings, history and PDF report.

HOW IT WORKS
- Flask: web application and routes.
- Pillow: opens images, converts to grayscale and calculates image statistics.
- Tesseract + pytesseract: reads visible text from the image.
- Regular expressions: find labels, IDs and dates in OCR text.
- Python date handling: checks date formats, future DOB, date order and expiry.
- SQLite: stores screening history.
- ReportLab: creates downloadable PDF reports.

RISK SCORE
The score is a simple rule-based review-priority score. It is not trained machine
learning and is not a probability that the document is forged.

TROUBLESHOOTING
- If you see "Tesseract was not found", install Tesseract and set TESSERACT_CMD.
- If Flask is missing, run: python -m pip install -r requirements.txt
- Stop the server with Ctrl+C in the terminal.
- Uploads and the SQLite database are stored in this project folder.
