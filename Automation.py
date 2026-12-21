import argparse
import csv
import os
import time
import pandas as pd
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import (
    NoSuchElementException,
    StaleElementReferenceException,
    ElementClickInterceptedException,
    ElementNotInteractableException,
    InvalidElementStateException,
)

EXCEL_PATH = "challenge.xlsx"
AUDIT_LOG_PATH = "audit_log.csv"
URL = "https://www.theautomationchallenge.com/"

FIELD_DEFS = [
    ("company_name", "company_name_input_field", ["company name"]),
    ("employer_identification_number", "ein_input_field", ["ein", "employer identification number"]),
    ("company_address", "address_input_field", ["address", "company address"]),
    ("sector", "sector_input_field", ["sector"]),
    ("automation_tool", "automation_tool_input_field", ["automation tool"]),
    ("annual_automation_saving", "annual_saving_input_field", ["annual saving", "annual automation saving"]),
    ("date_of_first_project", "date_input_field", ["date", "date of first project"]),
]

SUBMIT_XPATH = (
    "//button[contains(translate(normalize-space(.), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'submit')]"
    " | //input[@type='submit']"
    " | //*[@role='button' and contains(translate(normalize-space(.), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'submit')]"
)

ROUND_XPATH = "//*[contains(text(), 'Round ') and contains(text(), ' of 50')]"
CAPTCHA_XPATH = (
    "//iframe[contains(@src, 'recaptcha') or contains(@title, 'reCAPTCHA') or contains(@src, 'hcaptcha')]"
    " | //*[contains(translate(@id, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'captcha')]"
    " | //*[contains(translate(@class, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'captcha')]"
)


def parse_args():
    parser = argparse.ArgumentParser(description="Automation Challenge runner")
    parser.add_argument(
        "--sector-mode",
        choices=["keep", "na", "mode"],
        default="keep",
        help="Cara menangani sel 'sector' kosong: keep (biarkan kosong), na ('N/A'), mode (nilai sektor terbanyak di Excel).",
    )
    return parser.parse_args()


def load_rows(path: str, sector_mode: str = "keep") -> list[dict[str, str]]:
    df = pd.read_excel(path, sheet_name="data", dtype=str).fillna("")
    non_empty_sectors = [str(v).strip() for v in df.get("sector", []) if str(v).strip()]
    sector_mode_val = max(set(non_empty_sectors), key=non_empty_sectors.count) if non_empty_sectors else "N/A"

    fallback_val = ""
    if sector_mode == "na":
        fallback_val = "N/A"
    elif sector_mode == "mode":
        fallback_val = sector_mode_val

    rows = []
    empty_sector_rounds = []
    for idx, raw in enumerate(df.to_dict(orient="records"), start=1):
        row = {k: str(v).strip() for k, v in raw.items()}
        if not row.get("sector"):
            empty_sector_rounds.append(idx)
            if fallback_val:
                row["sector"] = fallback_val
        rows.append(row)

    if empty_sector_rounds:
        print(
            f"[INFO] Kolom 'sector' kosong di {len(empty_sector_rounds)} ronde: {empty_sector_rounds} "
            f"(mode={sector_mode}, fallback='{fallback_val}')"
        )
    return rows


def has_visible_captcha(driver) -> bool:
    try:
        for el in driver.find_elements(By.XPATH, CAPTCHA_XPATH):
            if el.is_displayed() and el.size.get("width", 0) > 40 and el.size.get("height", 0) > 40:
                return True
    except StaleElementReferenceException:
        pass
    return False


def pause_if_recaptcha(driver, context_msg: str = ""):
    if has_visible_captcha(driver):
        suffix = f" ({context_msg})" if context_msg else ""
        input(f"reCAPTCHA/verifikasi muncul{suffix}! Selesaikan di browser lalu tekan ENTER...")


def get_round_number(driver) -> int | None:
    try:
        for el in driver.find_elements(By.XPATH, ROUND_XPATH):
            txt = (el.text or "").strip()
            if "Round " in txt and " of 50" in txt:
                part = txt.split("Round ", 1)[1].split(" of 50", 1)[0].strip()
                if part.isdigit():
                    return int(part)
    except StaleElementReferenceException:
        pass
    return None


def resolve_round_inputs(driver) -> dict[str, tuple]:
    snapshot = driver.execute_script(
        """
        const isVis = (el) => {
            if (!el) return false;
            const r = el.getBoundingClientRect();
            const s = getComputedStyle(el);
            return r.width > 10 && r.height > 10 && s.display !== 'none' && s.visibility !== 'hidden' && parseFloat(s.opacity || '1') > 0.05;
        };

        const inputs = Array.from(document.querySelectorAll('input')).filter((el) => {
            const t = (el.type || '').toLowerCase();
            return !['hidden', 'submit', 'button', 'checkbox', 'radio', 'file'].includes(t) && !el.disabled && isVis(el);
        });

        const labels = [];
        const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT);
        let node;
        while ((node = walker.nextNode())) {
            const tag = node.tagName;
            if (['SCRIPT', 'STYLE', 'INPUT', 'BUTTON', 'TEXTAREA', 'SELECT'].includes(tag)) continue;
            if (node.children.length > 2) continue;
            const txt = (node.innerText || '').trim().toLowerCase();
            if (!txt || txt.length > 45) continue;
            if (!isVis(node)) continue;
            const r = node.getBoundingClientRect();
            labels.push({
                id: node.id || '',
                htmlFor: node.htmlFor || '',
                text: txt,
                cx: r.left + r.width / 2,
                cy: r.top + r.height / 2
            });
        }

        const inputMeta = inputs.map((el, idx) => {
            const r = el.getBoundingClientRect();
            return {
                idx,
                id: el.id || '',
                name: el.name || '',
                ariaLabel: (el.getAttribute('aria-label') || '').trim().toLowerCase(),
                placeholder: (el.getAttribute('placeholder') || '').trim().toLowerCase(),
                labelledBy: (el.getAttribute('aria-labelledby') || '').trim(),
                cx: r.left + r.width / 2,
                cy: r.top + r.height / 2
            };
        });

        return { inputs, inputMeta, labels };
        """
    )

    inputs = snapshot["inputs"]
    input_meta = snapshot["inputMeta"]
    labels = snapshot["labels"]
    label_by_id = {lb["id"]: lb for lb in labels if lb["id"]}

    mapping: dict[str, tuple] = {}
    used_indices: set[int] = set()

    def match_hints(text: str, hints: list[str]) -> bool:
        t = " ".join(text.split())
        for h in hints:
            if t == h:
                return True
            if h == "date":
                if t == "date" or t.startswith("date ") or t.endswith(" date"):
                    return True
            elif h in t:
                return True
        return False

    for col_name, id_prefix, hints in FIELD_DEFS:
        chosen_idx = None
        method = ""
        lbl_txt = ""

        for lb in labels:
            if lb["htmlFor"] and match_hints(lb["text"], hints):
                for m in input_meta:
                    if m["idx"] not in used_indices and m["id"] == lb["htmlFor"]:
                        chosen_idx = m["idx"]
                        method = "label_for"
                        lbl_txt = lb["text"]
                        break
            if chosen_idx is not None:
                break

        if chosen_idx is None:
            for m in input_meta:
                if m["idx"] in used_indices or not m["labelledBy"]:
                    continue
                ref_texts = " ".join(label_by_id[rid]["text"] for rid in m["labelledBy"].split() if rid in label_by_id)
                if ref_texts and match_hints(ref_texts, hints):
                    chosen_idx = m["idx"]
                    method = "aria_labelledby"
                    lbl_txt = ref_texts
                    break

        if chosen_idx is None:
            for m in input_meta:
                if m["idx"] in used_indices:
                    continue
                blob = f"{m['id']} {m['name']} {m['ariaLabel']} {m['placeholder']}".lower()
                if id_prefix in blob or any(h in blob for h in hints):
                    chosen_idx = m["idx"]
                    method = "attr_match"
                    lbl_txt = blob.strip()[:40]
                    break

        if chosen_idx is not None:
            used_indices.add(chosen_idx)
            mapping[col_name] = (inputs[chosen_idx], input_meta[chosen_idx]["id"], method, lbl_txt)

    for col_name, id_prefix, hints in FIELD_DEFS:
        if col_name in mapping:
            continue
        matched_labels = [lb for lb in labels if match_hints(lb["text"], hints)]
        best_idx = None
        best_score = float("inf")
        best_lbl = ""

        for lb in matched_labels:
            for m in input_meta:
                if m["idx"] in used_indices:
                    continue
                dy = m["cy"] - lb["cy"]
                dx = m["cx"] - lb["cx"]
                v_pen = 0 if -20 <= dy <= 110 else abs(dy) * 4
                h_pen = 0 if -120 <= dx <= 450 else abs(dx) * 2
                score = (dx * dx + dy * dy) ** 0.5 + v_pen + h_pen
                if score < best_score:
                    best_score = score
                    best_idx = m["idx"]
                    best_lbl = lb["text"]

        if best_idx is not None:
            used_indices.add(best_idx)
            mapping[col_name] = (inputs[best_idx], input_meta[best_idx]["id"], "geometry", best_lbl)

    return mapping


def set_input_value(driver, el, value: str):
    try:
        el.click()
        el.clear()
    except (ElementNotInteractableException, InvalidElementStateException, ElementClickInterceptedException):
        driver.execute_script("arguments[0].focus();", el)
        el.send_keys(Keys.CONTROL, "a")
        el.send_keys(Keys.BACKSPACE)

    if (el.get_attribute("value") or "") != "":
        el.send_keys(Keys.CONTROL, "a")
        el.send_keys(Keys.BACKSPACE)

    if value:
        el.send_keys(value)

    driver.execute_script(
        """
        const el = arguments[0];
        el.dispatchEvent(new Event('input', { bubbles: true }));
        el.dispatchEvent(new Event('change', { bubbles: true }));
        el.dispatchEvent(new Event('blur', { bubbles: true }));
        """,
        el,
    )

    actual = (el.get_attribute("value") or "").strip()
    if value and actual != value:
        driver.execute_script(
            """
            const el = arguments[0];
            const val = arguments[1];
            const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
            el.focus();
            setter.call(el, val);
            el.dispatchEvent(new Event('input', { bubbles: true }));
            el.dispatchEvent(new Event('change', { bubbles: true }));
            el.dispatchEvent(new Event('blur', { bubbles: true }));
            """,
            el,
            value,
        )


def click_submit_fast(driver, wait: WebDriverWait):
    submit_btn = wait.until(EC.presence_of_element_located((By.XPATH, SUBMIT_XPATH)))
    try:
        submit_btn.click()
        return
    except (ElementClickInterceptedException, ElementNotInteractableException, StaleElementReferenceException):
        pass

    btns = [b for b in driver.find_elements(By.XPATH, SUBMIT_XPATH) if b.is_displayed() and b.is_enabled()]
    target = btns[0] if btns else submit_btn
    driver.execute_script("arguments[0].scrollIntoView({block: 'center'});", target)
    try:
        ActionChains(driver).move_to_element(target).click().perform()
    except Exception:
        driver.execute_script("arguments[0].click();", target)


def fill_row_fields(driver, row: dict[str, str], row_idx: int) -> list[dict]:
    mapping = resolve_round_inputs(driver)
    audit_entries = []

    for col_name, id_prefix, hints in FIELD_DEFS:
        expected = row[col_name]
        matched_id = ""
        method = "missing"
        lbl_matched = ""
        actual = ""
        status = "EMPTY_EXPECTED" if expected == "" else "ERR:MISSING"

        if col_name in mapping:
            el, matched_id, method, lbl_matched = mapping[col_name]
            for attempt in range(3):
                pause_if_recaptcha(driver, f"baris {row_idx}, {col_name}")
                try:
                    set_input_value(driver, el, expected)
                    actual = (el.get_attribute("value") or "").strip()
                    if expected == "":
                        status = "EMPTY_EXPECTED"
                    else:
                        status = "OK" if actual == expected else "MISMATCH"
                    break
                except StaleElementReferenceException:
                    mapping = resolve_round_inputs(driver)
                    if col_name in mapping:
                        el, matched_id, method, lbl_matched = mapping[col_name]
                    time.sleep(0.05)
                except (ElementNotInteractableException, InvalidElementStateException) as err:
                    status = f"ERR:{type(err).__name__}"
                    time.sleep(0.08 * (attempt + 1))

        audit_entries.append({
            "round": row_idx,
            "field": col_name,
            "method": method,
            "label_matched": lbl_matched,
            "matched_id": matched_id,
            "expected": expected,
            "actual": actual,
            "status": status,
        })

    return audit_entries


def wait_round_advance(driver, round_before: int | None, timeout_sec: float = 3.0) -> bool:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        pause_if_recaptcha(driver, f"menunggu ronde > {round_before}")
        round_now = get_round_number(driver)

        if round_before is not None and round_now is not None and round_now > round_before:
            return True

        if round_before == 50 and round_now is None:
            body_txt = (driver.find_element(By.TAG_NAME, "body").text or "").lower()
            if any(k in body_txt for k in ("accuracy", "leaderboard", "certificate", "completed", "score", "try again")):
                return True

        time.sleep(0.05)
    return False


def fill_and_submit_row(driver, wait: WebDriverWait, row: dict[str, str], row_idx: int) -> list[dict]:
    round_before = get_round_number(driver)
    audit_entries = fill_row_fields(driver, row, row_idx)

    for submit_attempt in range(3):
        pause_if_recaptcha(driver, f"submit baris {row_idx}")
        click_submit_fast(driver, wait)

        if wait_round_advance(driver, round_before, timeout_sec=3.0):
            return audit_entries

        if submit_attempt < 2:
            audit_entries = fill_row_fields(driver, row, row_idx)

    print(f"[WARN] Baris {row_idx} (Round {round_before}) belum naik otomatis.")
    input("Cek browser (CAPTCHA/pop-up/submit manual jika perlu), lalu tekan ENTER untuk lanjut...")
    if wait_round_advance(driver, round_before, timeout_sec=2.0):
        return audit_entries

    raise RuntimeError(f"Ronde tidak bertambah setelah submit di baris {row_idx} (Round {round_before}).")


def main():
    args = parse_args()
    rows = load_rows(EXCEL_PATH, sector_mode=args.sector_mode)

    options = webdriver.ChromeOptions()
    profile_dir = os.path.abspath("chrome-profile")
    os.makedirs(profile_dir, exist_ok=True)
    options.add_argument(f"--user-data-dir={profile_dir}")
    options.add_argument("--profile-directory=Default")
    options.add_argument("--start-maximized")

    driver = webdriver.Chrome(options=options)
    wait = WebDriverWait(driver, 10)

    all_audit = []
    try:
        driver.get(URL)
        input("Klik 'Start' di browser, lalu tekan ENTER di terminal...")

        start_ts = time.perf_counter()
        for idx, row in enumerate(rows, start=1):
            pause_if_recaptcha(driver, f"awal baris {idx}")
            entries = fill_and_submit_row(driver, wait, row, idx)
            all_audit.extend(entries)
            issues = [e for e in entries if e["status"] not in ("OK", "EMPTY_EXPECTED")]
            empty_cnt = sum(1 for e in entries if e["status"] == "EMPTY_EXPECTED")
            round_after = get_round_number(driver)
            methods = ",".join(sorted({e["method"] for e in entries}))
            print(
                f"[{idx}/{len(rows)}] {row['company_name']} -> Next: {round_after} | "
                f"issues={len(issues)} | empty={empty_cnt} | via={methods}"
            )

        elapsed = time.perf_counter() - start_ts
        print(f"Selesai 50 baris dalam {elapsed:.2f} detik.")
        input("Screenshot hasil skor & waktu, lalu tekan ENTER untuk menutup browser...")
    finally:
        if all_audit:
            with open(AUDIT_LOG_PATH, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(
                    f,
                    fieldnames=["round", "field", "method", "label_matched", "matched_id", "expected", "actual", "status"],
                )
                writer.writeheader()
                writer.writerows(all_audit)
            ok_cnt = sum(1 for e in all_audit if e["status"] == "OK")
            empty_cnt = sum(1 for e in all_audit if e["status"] == "EMPTY_EXPECTED")
            bad_cnt = len(all_audit) - ok_cnt - empty_cnt
            print(
                f"Audit log tersimpan ke {AUDIT_LOG_PATH} "
                f"(OK={ok_cnt}, EMPTY_EXPECTED={empty_cnt}, OTHER={bad_cnt})"
            )
        driver.quit()


if __name__ == "__main__":
    main()