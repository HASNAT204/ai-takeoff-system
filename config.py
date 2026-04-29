import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).parent

DATASET_ROOTS = [
    Path("/Users/macpro/Desktop/assessment/AI Takeoff Builder Challenge - Assessment 1.0"),
    Path("/Users/macpro/Desktop/assessment/AI Takeoff Builder Challenge - Assessment 1.0 2"),
]

SAMPLE_SUBDIR = "01_Sample_Projects_With_Expected_Output"
CHALLENGE_SUBDIR = "02_Challenge_Projects_Project_Files_Only"
MANIFEST_CSV = DATASET_ROOTS[0] / "00_READ_ME_FIRST" / "candidate_project_manifest.csv"

DB_PATH = BASE_DIR / "takeoff.db"
OUTPUTS_DIR = BASE_DIR / "outputs"

ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL = "claude-sonnet-4-6"

# PDF processing
PDF_DPI = 150
MAX_PAGES_PER_VISION_CALL = 5
MAX_TEXT_CHARS_PER_CALL = 60_000
MAX_PDFS_LARGE_PROJECT = 25     # cap for projects with 100+ PDFs

# API rate limiting
API_CALLS_PER_MINUTE = 40
RETRY_MAX = 3
RETRY_DELAY_BASE = 2.0

# Scoring thresholds
FUZZY_MATCH_THRESHOLD = 0.60
QTY_MISMATCH_PCT_THRESHOLD = 10.0

# File type mappings
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".gif"}
PDF_EXTENSIONS = {".pdf"}
DOCX_EXTENSIONS = {".docx", ".doc"}
TXT_EXTENSIONS = {".txt"}
XLSX_EXTENSIONS = {".xlsx", ".xls"}
ZIP_EXTENSIONS = {".zip"}

# DOCX relevance filter keywords — if ONLY these appear with no construction terms, skip
IRRELEVANT_DOCX_KEYWORDS = {"digiprocure", "digibuild", "procurement software", "supply chain software"}
CONSTRUCTION_KEYWORDS = {"sf", "lf", "sq ft", "linear", "paint", "wall", "floor", "ceiling",
                          "tile", "carpet", "drywall", "framing", "roofing", "masonry",
                          "electrical", "plumbing", "hvac", "finish", "carpentry"}
