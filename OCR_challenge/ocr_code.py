import argparse
import os
import re
import shutil
import time
import urllib.parse
import urllib.request
import cv2
import numpy as np
import pandas as pd
import pytesseract
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

URL = "https://rpachallengeocr.azurewebsites.net/"
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DOWNLOAD_DIR = os.path.join(BASE_DIR, "invoices")
PROFILE_DIR = os.path.join(BASE_DIR, "chrome-profile")
OUTPUT_CSV = os.path.join(BASE_DIR, "submission.csv")
DEBUG_LOG = os.path.join(BASE_DIR, "ocr_debug.csv")

EXPECTED_COLUMNS = ["ID", "DueDate", "InvoiceNo", "InvoiceDate", "CompanyName", "TotalDue"]

START_XPATH = (
    "//button[normalize-space()='Start' or contains(translate(normalize-space(.), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'start')]"
    " | //a[normalize-space()='Start']"
    " | //input[@type='button' or @type='submit'][contains(translate(@value, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'start')]"
)

DATE_PATTERN = (
    r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}"
    r"|\d{4}[-/]\d{1,2}[-/]\d{1,2}"
    r"|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}"
)

COMPANY_SUFFIX_RE = re.compile(
    r"\b(?:inc\.?|llc\.?|ltd\.?|corp\.?|corporation|co\.?|company|group|plc)\b",
    re.I,
)
SKIP_COMPANY_RE = re.compile(
    r"(@|https?://|www\.|\bbill\s*to\b|\batt\s*:|\bpowered\s*by\b|\bbalance\s*due\b|\btotal\b)",
    re.I,
)


def configure_tesseract() -> str:
    candidates = [
        os.environ.get("TESSERACT_CMD", "").strip(),
        shutil.which("tesseract") or "",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    ]
    for path in candidates:
        if path and os.path.isfile(path):
            pytesseract.pytesseract.tesseract_cmd = path
            return path
    return ""


def parse_args():
    parser = argparse.ArgumentParser(description="RPA OCR Challenge runner")
    parser.add_argument("--sample-test", action="store_true", help="Uji sample1.jpg & sample2.jpg saja.")
    parser.add_argument("--cutoff-date", default="", help="Cutoff DueDate (DD-MM-YYYY). Kosong = hari ini.")
    parser.add_argument("--no-filter", action="store_true", help="Sertakan semua baris tanpa filter DueDate.")
    parser.add_argument("--no-auto-upload", action="store_true", help="Jangan auto-upload CSV; pause manual.")
    return parser.parse_args()


def create_driver() -> webdriver.Chrome:
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    os.makedirs(PROFILE_DIR, exist_ok=True)
    options = webdriver.ChromeOptions()
    options.add_argument(f"--user-data-dir={PROFILE_DIR}")
    options.add_argument("--profile-directory=Default")
    options.add_argument("--start-maximized")
    options.add_experimental_option(
        "prefs",
        {
            "download.default_directory": DOWNLOAD_DIR,
            "download.prompt_for_download": False,
            "plugins.always_open_pdf_externally": True,
        },
    )
    return webdriver.Chrome(options=options)


def click_start_button(driver, timeout: float = 15.0):
    wait = WebDriverWait(driver, timeout)
    btn = wait.until(EC.element_to_be_clickable((By.XPATH, START_XPATH)))
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", btn)
    try:
        btn.click()
    except Exception:
        driver.execute_script("arguments[0].click();", btn)
    wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, "table tbody tr")))


def is_valid_image_or_pdf(path: str) -> bool:
    if not path or not os.path.isfile(path) or os.path.getsize(path) < 512:
        return False
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        return True
    return cv2.imread(path) is not None


def download_url_with_cookies(driver, url: str, target_path: str) -> bool:
    if not url.startswith(("http://", "https://")):
        return False
    cookie_header = "; ".join(f"{c['name']}={c['value']}" for c in driver.get_cookies())
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0", "Cookie": cookie_header},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = resp.read()
        if len(data) < 512:
            return False
        with open(target_path, "wb") as f:
            f.write(data)
        return is_valid_image_or_pdf(target_path)
    except Exception:
        return False


def wait_new_download(before_files: set[str], download_dir: str = DOWNLOAD_DIR, timeout: float = 6.0) -> str | None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        current = set(os.listdir(download_dir))
        downloading = [f for f in current if f.endswith(".crdownload") or f.endswith(".tmp")]
        added = [f for f in (current - before_files) if not f.endswith((".crdownload", ".tmp"))]
        if added and not downloading:
            return max((os.path.join(download_dir, f) for f in added), key=os.path.getmtime)
        time.sleep(0.2)
    return None


def download_row_invoice(driver, link, row_id: str, download_dir: str) -> str:
    main_handle = driver.current_window_handle
    existing_handles = set(driver.window_handles)
    before_files = set(os.listdir(download_dir))

    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", link)
    href = (link.get_attribute("href") or "").strip()
    link.click()

    downloaded = wait_new_download(before_files, download_dir, timeout=6.0)
    if downloaded and os.path.exists(downloaded):
        ext = os.path.splitext(downloaded)[1].lower() or ".jpg"
        target = os.path.join(download_dir, f"{row_id}{ext}")
        if os.path.abspath(downloaded) != os.path.abspath(target):
            if os.path.exists(target):
                os.remove(target)
            shutil.move(downloaded, target)
        if is_valid_image_or_pdf(target):
            return target

    time.sleep(0.5)
    new_handles = [h for h in driver.window_handles if h not in existing_handles]
    if new_handles:
        tab = new_handles[-1]
        driver.switch_to.window(tab)
        cur_url = driver.current_url
        imgs = driver.find_elements(By.TAG_NAME, "img")
        src_url = imgs[0].get_attribute("src") if imgs else ""

        ext = os.path.splitext(urllib.parse.urlparse(src_url or cur_url).path)[1].lower()
        if ext not in (".jpg", ".jpeg", ".png", ".pdf"):
            ext = ".png"
        target = os.path.join(download_dir, f"{row_id}{ext}")

        if not download_url_with_cookies(driver, src_url or cur_url, target):
            png_target = os.path.join(download_dir, f"{row_id}.png")
            if imgs:
                imgs[0].screenshot(png_target)
            else:
                driver.save_screenshot(png_target)
            target = png_target

        driver.close()
        driver.switch_to.window(main_handle)
        return target if is_valid_image_or_pdf(target) else ""

    if href.startswith(("http://", "https://")):
        ext = os.path.splitext(urllib.parse.urlparse(href).path)[1].lower()
        if ext not in (".jpg", ".jpeg", ".png", ".pdf"):
            ext = ".jpg"
        target = os.path.join(download_dir, f"{row_id}{ext}")
        if download_url_with_cookies(driver, href, target):
            return target

    return ""


def read_table_page_rows(driver, timeout: float = 5.0) -> list[tuple[int, str, str]]:
    deadline = time.time() + timeout
    last_err = None
    while time.time() < deadline:
        try:
            rows = driver.execute_script(
                """
                const trs = Array.from(document.querySelectorAll('table tbody tr'));
                return trs.map((tr, idx) => {
                    const tds = Array.from(tr.querySelectorAll('td')).map(td => (td.innerText || '').trim());
                    return [idx, tds[1] || '', tds[2] || '', tds.length];
                });
                """
            )
            valid = [
                (idx, row_id, due_date)
                for idx, row_id, due_date, td_len in (rows or [])
                if td_len >= 4 and row_id
            ]
            if valid:
                return valid
        except Exception as exc:
            last_err = exc
        time.sleep(0.2)
    if last_err:
        raise last_err
    return []


def scrape_table_and_downloads(driver) -> list[dict]:
    records = []
    seen_ids = set()

    while True:
        page_meta = read_table_page_rows(driver)
        page_first_id = page_meta[0][1] if page_meta else ""

        for idx, row_id, due_date in page_meta:
            if row_id in seen_ids:
                continue
            seen_ids.add(row_id)

            target_path = ""
            for _ in range(3):
                try:
                    current_trs = driver.find_elements(By.CSS_SELECTOR, "table tbody tr")
                    if idx >= len(current_trs):
                        break
                    link = current_trs[idx].find_element(
                        By.CSS_SELECTOR, "td:last-child a, td:last-child button"
                    )
                    target_path = download_row_invoice(driver, link, row_id, DOWNLOAD_DIR)
                    break
                except Exception:
                    time.sleep(0.25)

            records.append({"ID": row_id, "DueDate": due_date, "invoice_file": target_path})

        next_btns = driver.find_elements(
            By.XPATH,
            "//a[normalize-space()='Next'] | //button[normalize-space()='Next']",
        )
        if not next_btns:
            break
        btn = next_btns[0]
        btn_cls = (btn.get_attribute("class") or "").lower()
        parent_cls = ""
        try:
            parent_cls = (btn.find_element(By.XPATH, "..").get_attribute("class") or "").lower()
        except Exception:
            pass
        if "disabled" in btn_cls or "disabled" in parent_cls:
            break

        driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", btn)
        btn.click()

        deadline = time.time() + 5.0
        while time.time() < deadline:
            try:
                next_rows = read_table_page_rows(driver, timeout=0.5)
                if next_rows and next_rows[0][1] != page_first_id:
                    break
            except Exception:
                pass
            time.sleep(0.15)

    return records


def ocr_passes(img_path: str) -> list[str]:
    img = cv2.imread(img_path)
    if img is None:
        return []
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    up = cv2.resize(gray, None, fx=2.5, fy=2.5, interpolation=cv2.INTER_CUBIC)
    _, otsu = cv2.threshold(up, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    adap = cv2.adaptiveThreshold(up, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 10)
    return [
        pytesseract.image_to_string(up, config="--psm 6"),
        pytesseract.image_to_string(otsu, config="--psm 6"),
        pytesseract.image_to_string(adap, config="--psm 4"),
    ]


def normalize_date_dd_mm_yyyy(raw: str) -> str:
    cleaned = re.sub(r"\s+", " ", (raw or "").strip())
    for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%b %d, %Y", "%B %d, %Y", "%m/%d/%Y", "%d/%m/%Y"):
        dt = pd.to_datetime(cleaned, format=fmt, errors="coerce")
        if not pd.isna(dt):
            return dt.strftime("%d-%m-%Y")
    dt = pd.to_datetime(cleaned, dayfirst=True, errors="coerce")
    return dt.strftime("%d-%m-%Y") if not pd.isna(dt) else cleaned


def normalize_amount(raw: str) -> str:
    cleaned = re.sub(r"[^0-9.]", "", (raw or "").replace(",", ""))
    try:
        return f"{float(cleaned):.2f}"
    except ValueError:
        return cleaned


def extract_company_name(lines: list[str]) -> str:
    for ln in lines[:10]:
        candidate = re.sub(r"\S*@\S+|https?://\S+|www\.\S+", " ", ln, flags=re.I)
        if SKIP_COMPANY_RE.search(candidate):
            continue
        if COMPANY_SUFFIX_RE.search(ln):
            cleaned = re.split(r"\b(?:invoice|inv\.?)\s*#?\s*\d*\b", ln, maxsplit=1, flags=re.I)[0].strip(" -–—|,")
            cleaned = re.sub(r"\S*@\S+|https?://\S+|www\.\S+", " ", cleaned).strip()
            return cleaned or ln.strip()

    for ln in lines[:3]:
        if SKIP_COMPANY_RE.search(ln) or re.fullmatch(r"(?i)invoice(?:\s+#?\d+)?", ln):
            continue
        return ln.strip()
    return ""


def parse_single_pass(text: str) -> dict[str, str]:
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines() if ln.strip()]
    joined = "\n".join(lines)

    explicit_numbers = re.findall(
        r"\binvoice\s*(?:no\.?|number|num|#)\s*[:\-]?\s*#?\s*(\d{3,})\b",
        joined,
        re.I,
    )
    if explicit_numbers:
        inv_no = explicit_numbers[-1]
    else:
        hash_numbers = re.findall(r"(?m)^#\s*(\d{3,})\b", joined)
        generic_numbers = re.findall(r"\binvoice\s+(\d{3,})\b", joined, re.I)
        inv_no = (hash_numbers or generic_numbers or [""])[-1]

    inv_date = ""
    m_dt = re.search(rf"(?:invoice\s*date|date|issued)\s*[:\-]?\s*({DATE_PATTERN})", joined, re.I)
    if not m_dt:
        m_dt = re.search(rf"({DATE_PATTERN})", joined, re.I)
    if m_dt:
        inv_date = normalize_date_dd_mm_yyyy(m_dt.group(1))

    company = extract_company_name(lines)

    total_due = ""
    m_bal = re.search(r"balance\s*due\s*[:\-]?\s*[$€£]?\s*([0-9,]+\.[0-9]{2})", joined, re.I)
    if m_bal:
        total_due = normalize_amount(m_bal.group(1))
    else:
        m_tot = re.findall(r"(?im)^.*?\btotal\b[^0-9]*([0-9,]+\.[0-9]{2})", joined)
        if m_tot:
            total_due = normalize_amount(m_tot[-1])
        else:
            nums = re.findall(r"[$€£]\s*([0-9,]+\.[0-9]{2})", joined)
            if nums:
                total_due = normalize_amount(nums[-1])

    return {
        "InvoiceNo": inv_no,
        "InvoiceDate": inv_date,
        "CompanyName": company,
        "TotalDue": total_due,
    }


def extract_invoice_fields(file_path: str) -> tuple[dict[str, str], str]:
    merged = {"InvoiceNo": "", "InvoiceDate": "", "CompanyName": "", "TotalDue": ""}
    if not is_valid_image_or_pdf(file_path):
        return merged, ""

    ext = os.path.splitext(file_path)[1].lower()
    passes: list[str] = []
    if ext == ".pdf":
        try:
            import pypdf
            reader = pypdf.PdfReader(file_path)
            txt = "\n".join((p.extract_text() or "") for p in reader.pages).strip()
            if txt:
                passes.append(txt)
        except Exception:
            pass
        if not passes:
            try:
                import pypdfium2 as pdfium
                doc = pdfium.PdfDocument(file_path)
                for i in range(len(doc)):
                    tmp_png = os.path.join(DOWNLOAD_DIR, f"_tmp_p{i}.png")
                    doc[i].render(scale=2.0).to_pil().save(tmp_png)
                    passes.extend(ocr_passes(tmp_png))
                    os.remove(tmp_png)
            except Exception:
                pass
    else:
        passes = ocr_passes(file_path)

    parsed_passes = [parse_single_pass(txt) for txt in passes]
    for key in merged:
        values = [parsed[key] for parsed in parsed_passes if parsed.get(key)]
        if values:
            merged[key] = max(set(values), key=values.count)

    preview = " | ".join(re.sub(r"\s+", " ", p).strip() for p in passes)[:240]
    return merged, preview


def upload_csv_if_present(driver, csv_path: str) -> bool:
    inputs = driver.find_elements(By.CSS_SELECTOR, "input[type='file']")
    if not inputs:
        return False
    inputs[0].send_keys(os.path.abspath(csv_path))

    submit_btns = driver.find_elements(
        By.XPATH,
        "//button[contains(translate(normalize-space(.), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'submit')"
        " or contains(translate(normalize-space(.), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'upload')]"
        " | //input[@type='submit']",
    )
    if submit_btns:
        try:
            submit_btns[0].click()
        except Exception:
            driver.execute_script("arguments[0].click();", submit_btns[0])
    return True


def run_sample_test():
    tess_path = configure_tesseract()
    if not tess_path:
        raise RuntimeError("tesseract.exe tidak ditemukan. Set TESSERACT_CMD.")
    print(f"[INFO] Tesseract: {tess_path}")
    for name in ("sample1.jpg", "sample2.jpg"):
        path = os.path.join(BASE_DIR, name)
        if os.path.exists(path):
            parsed, preview = extract_invoice_fields(path)
            print(f"=== {name} ===", parsed)
            print("  preview:", preview)


def main():
    args = parse_args()
    if args.sample_test:
        run_sample_test()
        return

    tess_path = configure_tesseract()
    if not tess_path:
        raise RuntimeError("tesseract.exe tidak ditemukan. Set TESSERACT_CMD.")

    cutoff = (
        pd.to_datetime(args.cutoff_date, format="%d-%m-%Y", errors="raise").normalize()
        if args.cutoff_date
        else pd.Timestamp.today().normalize()
    )

    driver = create_driver()
    debug_rows = []
    output_rows = []
    try:
        driver.get(URL)
        click_start_button(driver)
        raw_records = scrape_table_and_downloads(driver)

        for rec in raw_records:
            due_dt = pd.to_datetime(rec["DueDate"], format="%d-%m-%Y", errors="coerce")
            if pd.isna(due_dt):
                due_dt = pd.to_datetime(rec["DueDate"], dayfirst=True, errors="coerce")

            in_scope = args.no_filter or (not pd.isna(due_dt) and due_dt <= cutoff)
            fields = {"InvoiceNo": "", "InvoiceDate": "", "CompanyName": "", "TotalDue": ""}
            preview = ""
            if in_scope:
                inv_path = rec["invoice_file"]
                if not is_valid_image_or_pdf(inv_path):
                    print(f"[WARN] File invoice tidak valid/kosong untuk ID={rec['ID']}: {inv_path}")
                fields, preview = extract_invoice_fields(inv_path)
                output_rows.append({
                    "ID": rec["ID"],
                    "DueDate": due_dt.strftime("%d-%m-%Y") if not pd.isna(due_dt) else rec["DueDate"],
                    **fields,
                })

            debug_rows.append({
                "ID": rec["ID"],
                "DueDate": rec["DueDate"],
                "in_scope": in_scope,
                "file": os.path.basename(rec["invoice_file"]),
                **fields,
                "ocr_preview": preview,
            })

        out_df = pd.DataFrame(output_rows, columns=EXPECTED_COLUMNS)
        out_df.to_csv(OUTPUT_CSV, index=False, lineterminator="\n")
        pd.DataFrame(debug_rows).to_csv(DEBUG_LOG, index=False, lineterminator="\n")

        missing = out_df[EXPECTED_COLUMNS].apply(lambda s: s.astype(str).str.strip().eq("")).sum().to_dict()
        print(f"Total baris: {len(raw_records)} | Lolos filter (<= {cutoff.strftime('%d-%m-%Y')}): {len(out_df)}")
        print("Field kosong pada submission.csv:", missing)

        if args.no_auto_upload or not upload_csv_if_present(driver, OUTPUT_CSV):
            input("Periksa submission.csv & ocr_debug.csv, upload manual di browser, lalu tekan ENTER...")
        else:
            time.sleep(3)
    finally:
        driver.quit()


if __name__ == "__main__":
    main()
