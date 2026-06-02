"""
Bulk AMD Developer Portal registration using Camoufox (Firefox anti-detect)
Usage: python amd_register.py accounts.txt [--workers 2] [--no-headless]

Flow per account:
  1. Navigate to AMD sign-up form
  2. Fill registration (faker name, email, company, location)
  3. Login to Gmail to retrieve Access Token from AMD email
  4. Activate AMD account with token + password
  5. Login via OKTA API → get bearer token
  6. Submit Digital Ocean credit request (Marketo form)

accounts.txt format (one per line):
  email:gmail_password
  email:gmail_password:company  (optional company)
"""

import argparse
import asyncio
import base64
import codecs
import hashlib
import os
import random
import re
import signal
import string
import sys
import time
from datetime import datetime
from urllib.parse import urlparse, parse_qs

import httpx
from camoufox.async_api import AsyncCamoufox
from faker import Faker

fake = Faker()


# --- Config -------------------------------------------------------------------

DEFAULT_WORKERS = 2
DEFAULT_AMD_PASSWORD = "Lolipop1902@"
DEFAULT_LOCATION = "Indonesia"
ACCOUNT_TIMEOUT = 300  # 5 min per account (Gmail can be slow)
MAX_RETRIES = 1
SIGNUP_URL = "https://www.amd.com/en/registration/ai-dev-program-sign-up-form.html?custtarg=aHR0cHM6Ly9kZXZlbG9wZXIuYW1kLmNvbT9SZWxheVN0YXRlPQ=="
GMAIL_URL = "https://mail.google.com"
CREDIT_URL = "https://anchor.digitalocean.com/amd-cloud-free-credit.html"

# OKTA Config
OKTA = "https://login.amd.com"
DEV_AMD = "https://developer.amd.com"
OKTA_CLIENT_ID = "0oa10nnl4wplbzM16698"
OKTA_REDIRECT = "https://developer.amd.com/auth/callback"
OKTA_EMAIL_AUTH = "aut1uh73i3v040uEU697"

# --- Credit Form Data ---------------------------------------------------------

USE_CASES = [
    "I am building an AI-powered medical imaging diagnostic tool. We need GPU compute to train and serve our models.",
    "Working on large language model fine-tuning for low-resource languages. Need AMD GPU access to evaluate ROCm compatibility.",
    "Developing open-source computer vision framework for autonomous navigation. Testing inference performance on AMD hardware.",
    "Building a real-time speech-to-text system for accessibility. Need GPU cloud for model serving and benchmarking.",
    "Research on diffusion models for scientific simulation. Evaluating AMD GPU performance for our training pipeline.",
    "Creating an AI-powered code review tool. Need GPU compute for running inference on large code models.",
    "Working on multimodal AI research. Testing AMD ROCm support for our custom kernels.",
    "Building a recommendation engine. Need GPU cloud for training and A/B testing different architectures.",
    "Developing NLP tools for sentiment analysis. Evaluating AMD cloud for batch inference workloads.",
    "Research on federated learning. Testing AMD GPU compatibility with our federated framework.",
]

OUTCOMES = [
    "Evaluate AMD GPU performance for training and inference workloads",
    "Benchmark AMD ROCm against CUDA for our deep learning pipeline",
    "Deploy production AI models on AMD cloud infrastructure",
    "Test compatibility of our ML framework with AMD GPUs",
    "Migrate AI workloads from NVIDIA to AMD ecosystem",
    "Validate AMD GPU cloud for research computing needs",
]

OKTA_UA = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36 Edg/148.0.0.0",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36",
]

DEV_TYPES = [
    "Independent developer",
    "Member of opensource project",
    "Member of a corporation",
]

# --- Shutdown -----------------------------------------------------------------

_stop = False


def _signal_handler(sig, frame):
    global _stop
    if _stop:
        print("\nForce exit.", file=sys.stderr)
        os._exit(1)
    print("\nShutting down (Ctrl+C again to force)...", file=sys.stderr)
    _stop = True


# --- Logging ------------------------------------------------------------------

_start_time = time.time()


def log(label: str, acc_start: float, msg: str):
    timestamp = datetime.now().strftime("%H:%M:%S")
    elapsed = f"{time.time() - acc_start:.0f}s"
    print(f"{timestamp} | {label:<25} | {msg:<55} | {elapsed}", file=sys.stderr)


# --- Account Reader -----------------------------------------------------------

def read_accounts(path: str) -> list[dict]:
    """Read accounts from file. Format: email:gmail_password[:company]"""
    accounts = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(":")
            if len(parts) < 2:
                print(f"WARN: Skipping invalid line: {line[:50]}", file=sys.stderr)
                continue
            account = {
                "first_name": fake.first_name(),
                "last_name": fake.last_name(),
                "email": parts[0].strip(),
                "gmail_password": parts[1].strip(),
                "company": parts[2].strip() if len(parts) > 2 else "None",
                "github": parts[0].strip().split("@")[0].replace(".", ""),
            }
            accounts.append(account)
    return accounts


# --- Gmail: Handle Gaplustos (Workspace ToS) ---------------------------------

async def handle_gaplustos(page, label: str, acc_start: float):
    """Handle Google Workspace Terms of Service page."""
    log(label, acc_start, "Handling gaplustos ToS")
    await asyncio.sleep(3)

    for _ in range(3):
        await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
        await asyncio.sleep(1)

    clicked = await page.evaluate("""() => {
        const keywords = ['saya mengerti', 'i understand', 'terima', 'accept', 'saya setuju', 'i agree', 'confirm'];
        const inputs = document.querySelectorAll('input[type="submit"], input[type="button"]');
        for (const el of inputs) {
            const val = (el.value || '').trim().toLowerCase();
            for (const kw of keywords) {
                if (val.includes(kw)) {
                    el.scrollIntoView();
                    el.click();
                    return 'input: ' + val;
                }
            }
        }
        const elements = document.querySelectorAll('button, [role="button"], a, span');
        for (const el of elements) {
            const text = (el.innerText || el.textContent || '').trim().toLowerCase();
            for (const kw of keywords) {
                if (text.includes(kw)) {
                    el.scrollIntoView();
                    el.click();
                    return 'element: ' + text.substring(0, 30);
                }
            }
        }
        const form = document.querySelector('form#tos_form, form');
        if (form) { form.submit(); return 'form submit'; }
        return false;
    }""")

    if not clicked:
        for text in ["I understand", "Saya mengerti", "Accept", "Terima", "I agree"]:
            try:
                btn = page.locator(f"text='{text}'")
                if await btn.count() > 0:
                    await btn.first.scroll_into_view_if_needed()
                    await btn.first.click(force=True)
                    break
            except Exception:
                continue

    await asyncio.sleep(3)


# --- Gmail: Login & Extract Token ---------------------------------------------

async def gmail_get_token(page, email: str, gmail_password: str, label: str, acc_start: float) -> str | None:
    """Login to Gmail and extract AMD Access Token from inbox."""
    log(label, acc_start, "Navigating to Gmail")
    await page.goto(GMAIL_URL, wait_until="domcontentloaded", timeout=30000)
    await asyncio.sleep(3)

    # Check if already logged in
    current_url = page.url
    if "mail.google.com/mail" in current_url and "inbox" in current_url.lower():
        log(label, acc_start, "Already logged into Gmail")
    else:
        # Fill email
        log(label, acc_start, "Gmail: filling email")
        try:
            await page.wait_for_selector("#identifierId, input[type='email']", timeout=30000)
        except Exception:
            # Maybe we're on a different page
            await page.goto("https://accounts.google.com/signin", wait_until="domcontentloaded", timeout=30000)
            await page.wait_for_selector("#identifierId, input[type='email']", timeout=30000)

        await asyncio.sleep(1)
        await page.fill("#identifierId", email)
        await asyncio.sleep(0.5)

        # Click Next
        next_btn = page.locator("#identifierNext button")
        await next_btn.first.click()
        await asyncio.sleep(5)

        # Fill password
        log(label, acc_start, "Gmail: filling password")
        await page.wait_for_selector("input[type='password']", timeout=30000)
        await asyncio.sleep(1)
        password_input = page.locator("input[type='password']:visible")
        await password_input.fill(gmail_password)
        await asyncio.sleep(0.5)

        # Click Next
        pass_next = page.locator("#passwordNext button")
        await pass_next.first.click()
        await asyncio.sleep(5)

        # Handle post-login (gaplustos, etc.)
        deadline = time.time() + 60
        while time.time() < deadline:
            if _stop:
                return None
            current_url = page.url
            if "gaplustos" in current_url:
                await handle_gaplustos(page, label, acc_start)
                await asyncio.sleep(3)
                continue
            if "mail.google.com" in current_url:
                break
            if "myaccount.google.com" in current_url:
                # Redirect to Gmail
                await page.goto(GMAIL_URL, wait_until="domcontentloaded", timeout=30000)
                await asyncio.sleep(3)
                break
            await asyncio.sleep(2)

    # Wait for inbox to load
    log(label, acc_start, "Waiting for inbox")
    await asyncio.sleep(5)

    # Wait for AMD email (poll up to 120 seconds)
    token = None
    poll_deadline = time.time() + 120
    attempt = 0

    while time.time() < poll_deadline:
        if _stop:
            return None
        attempt += 1

        # First: check page text for token (visible in preview snippet)
        page_text = await page.evaluate("() => document.body.innerText || ''")
        match = re.search(r'Access Token is:\s*(\S{15,40})', page_text)
        if match:
            token = match.group(1)
            log(label, acc_start, f"Found token: {token}")
            return token

        # Alternative pattern
        match = re.search(r'Token is:\s*(\S{15,40})', page_text)
        if match:
            token = match.group(1)
            log(label, acc_start, f"Found token: {token}")
            return token

        if attempt % 3 == 0:
            log(label, acc_start, f"Polling for AMD email... ({attempt})")
            try:
                await page.reload(wait_until="domcontentloaded", timeout=15000)
            except Exception:
                pass
            await asyncio.sleep(3)

        await asyncio.sleep(5)

    log(label, acc_start, "ERROR: Could not find AMD token in Gmail")
    return None


# --- Akamai Challenge Handler -------------------------------------------------

async def wait_for_akamai(page, label: str, acc_start: float, expected_url_part: str, form_selector: str) -> str:
    """
    Wait for Akamai challenge to resolve after form submit.
    Akamai pattern: submit → "Challenge Validation"/"Processing" → reverts back to form.
    If stuck on "Processing" for >15s, we force navigate back (= resubmit).
    
    Returns:
      'proceed'  - reached expected next page (success)
      'reverted' - Akamai done, page reverted back to form (need re-submit)
      'timeout'  - stuck
    """
    akamai_start = None
    deadline = time.time() + 60

    while time.time() < deadline:
        await asyncio.sleep(3)
        current_url = page.url
        title = await page.title()

        # Reached the expected next page
        if expected_url_part in current_url.lower():
            return "proceed"

        # Akamai challenge/processing page
        if "challenge" in title.lower() or "processing" in title.lower():
            if akamai_start is None:
                akamai_start = time.time()
                log(label, acc_start, "Akamai challenge in progress...")

            # If stuck on Akamai for >30s, force navigate back
            if time.time() - akamai_start > 30:
                log(label, acc_start, "Akamai stuck >15s, forcing back to resubmit")
                return "reverted"
            continue

        # Page loaded but not challenge - check if form is visible (= reverted)
        form_visible = await page.locator(form_selector).count() > 0
        if form_visible:
            return "reverted"

        # Not challenge, not form, not expected page - might be transitioning
        await asyncio.sleep(2)

    return "timeout"


# --- AMD: Fill & Submit Sign-Up Form ------------------------------------------

async def _fill_signup_form(page, account: dict, label: str, acc_start: float):
    """Fill sign-up form fields (reusable for re-submit after Akamai)."""
    # Wait for form to load
    try:
        await page.wait_for_selector("input[name='First_Name']", timeout=15000)
    except Exception:
        await asyncio.sleep(5)

    await asyncio.sleep(2)

    # Fill fields
    log(label, acc_start, "Filling form fields")
    await page.fill("input[name='First_Name']", account["first_name"])
    await asyncio.sleep(0.3)
    await page.fill("input[name='Last_Name']", account["last_name"])
    await asyncio.sleep(0.3)
    await page.fill("input[name='Email']", account["email"])
    await asyncio.sleep(0.3)
    await page.fill("input[name='Company']", account["company"])
    await asyncio.sleep(0.3)

    # Select Location
    location_select = page.locator("select[name='Country']")
    if await location_select.count() > 0:
        try:
            await location_select.first.select_option(label=DEFAULT_LOCATION)
        except Exception:
            try:
                await location_select.first.select_option(value="ID")
            except Exception:
                pass

    await asyncio.sleep(0.3)

    # Tick Cloud/data center (1st checkbox)
    all_checkboxes = page.locator("input[type='checkbox']:visible")
    checkbox_count = await all_checkboxes.count()
    if checkbox_count > 0:
        try:
            if not await all_checkboxes.nth(0).is_checked():
                await all_checkboxes.nth(0).check()
        except Exception:
            pass

    # Tick "By checking this box" sweepstakes (5th checkbox)
    if checkbox_count >= 5:
        try:
            if not await all_checkboxes.nth(4).is_checked():
                await all_checkboxes.nth(4).check()
        except Exception:
            pass

    await asyncio.sleep(0.5)


async def _click_join(page):
    """Click Join button."""
    join_btn = page.locator("button:has-text('Join')")
    if await join_btn.count() > 0:
        await join_btn.first.click()
    else:
        submit_btn = page.locator("button[type='submit'], input[type='submit']")
        if await submit_btn.count() > 0:
            await submit_btn.first.click()


# --- AMD: Sign Up Form --------------------------------------------------------

async def amd_signup(page, account: dict, label: str, acc_start: float) -> bool:
    """Fill and submit AMD sign-up form with Akamai retry."""
    log(label, acc_start, "Navigating to AMD sign-up")
    await page.goto(SIGNUP_URL, wait_until="domcontentloaded", timeout=30000)
    await asyncio.sleep(3)

    for attempt in range(1, 4):
        await _fill_signup_form(page, account, label, acc_start)
        log(label, acc_start, f"Clicking Join (attempt {attempt})")
        await _click_join(page)

        result = await wait_for_akamai(page, label, acc_start, "activate", "input[name='First_Name']")

        if result == "proceed":
            log(label, acc_start, "SUCCESS: Reached activation page")
            return True

        if result == "reverted":
            # Navigate back to form for resubmit
            log(label, acc_start, f"Navigating back to form for resubmit (attempt {attempt + 1})")
            await page.goto(SIGNUP_URL, wait_until="domcontentloaded", timeout=30000)
            await asyncio.sleep(3)
            continue

        # timeout
        break

    # Final check
    current_url = page.url
    if "activate" in current_url.lower():
        log(label, acc_start, "SUCCESS: Reached activation page")
        return True

    log(label, acc_start, f"FAILED: Could not pass sign-up. URL: {current_url[:80]}")
    return False


# --- AMD: Activate Account ----------------------------------------------------

async def _fill_activation_form(page, token: str, amd_password: str):
    """Fill activation form fields (reusable for re-submit after Akamai)."""
    try:
        await page.wait_for_selector("input[name='token']", timeout=15000)
    except Exception:
        await asyncio.sleep(5)

    await asyncio.sleep(1)

    # Fill Access Token
    await page.fill("input[name='token']", token)
    await asyncio.sleep(0.3)

    # Fill Password + Confirm
    password_inputs = page.locator("input[type='password']:visible")
    count = await password_inputs.count()
    if count >= 2:
        await password_inputs.nth(0).fill(amd_password)
        await asyncio.sleep(0.3)
        await password_inputs.nth(1).fill(amd_password)
    elif count == 1:
        await password_inputs.nth(0).fill(amd_password)
        await asyncio.sleep(1)
        confirm = page.locator("input[type='password']:visible")
        if await confirm.count() >= 2:
            await confirm.nth(1).fill(amd_password)

    await asyncio.sleep(0.5)


async def _click_activate(page):
    """Click Activate Account button."""
    activate_btn = page.locator("button:has-text('Activate')")
    if await activate_btn.count() > 0:
        await activate_btn.first.click()
    else:
        submit_btn = page.locator("button[type='submit'], input[type='submit']")
        if await submit_btn.count() > 0:
            await submit_btn.first.click()


async def amd_activate(page, token: str, amd_password: str, label: str, acc_start: float) -> bool:
    """Fill activation form with Akamai retry."""
    log(label, acc_start, f"Activating with token: {token}")

    # Navigate to activation page if needed
    current_url = page.url
    if "activate" not in current_url.lower():
        activate_url = "https://www.amd.com/en/registration/activate-account.html?custtarg=aHR0cHM6Ly9kZXZlbG9wZXIuYW1kLmNvbT9SZWxheVN0YXRlPQ=="
        await page.goto(activate_url, wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(3)

    activate_url = page.url

    for attempt in range(1, 4):
        await _fill_activation_form(page, token, amd_password)
        log(label, acc_start, f"Clicking Activate Account (attempt {attempt})")
        await _click_activate(page)

        result = await wait_for_akamai(page, label, acc_start, "login.amd.com", "input[name='token']")

        if result == "proceed":
            log(label, acc_start, "Account activated successfully")
            return True

        # Check for success page too
        current_url = page.url
        if "success" in current_url.lower() or "login" in current_url.lower():
            log(label, acc_start, "Account activated successfully")
            return True

        if result == "reverted":
            log(label, acc_start, f"Navigating back for resubmit (attempt {attempt + 1})")
            await page.goto(activate_url, wait_until="domcontentloaded", timeout=30000)
            await asyncio.sleep(3)
            continue

        break

    # Final check
    current_url = page.url
    page_text = await page.evaluate("() => document.body.innerText || ''")
    if "success" in current_url.lower() or "login" in current_url.lower():
        log(label, acc_start, "Account activated (reached next page)")
        return True
    if "activated" in page_text.lower() or "success" in page_text.lower():
        log(label, acc_start, "Account activated (confirmed by text)")
        return True

    log(label, acc_start, f"Activation status unclear. URL: {current_url[:80]}")
    return True  # Proceed anyway to try login


# --- OKTA PKCE Helpers --------------------------------------------------------

def _gen_cv(n=64):
    """Generate PKCE code_verifier."""
    return ''.join(random.choices(string.ascii_letters + string.digits + "-._~", k=n))

def _gen_cc(cv):
    """Generate PKCE code_challenge from verifier."""
    return base64.urlsafe_b64encode(hashlib.sha256(cv.encode()).digest()).rstrip(b'=').decode()

def _gen_rd(n=16):
    """Generate random state/nonce."""
    return ''.join(random.choices(string.ascii_lowercase + string.digits, k=n))

def _parse_state_token(html: str) -> str | None:
    """Extract stateToken from Okta HTML."""
    idx = html.find('"stateToken":"')
    if idx < 0:
        return None
    start = html.index('"', html.index(':', idx)) + 1
    i = start
    while i < len(html):
        if html[i] == '\\':
            i += 2
            continue
        if html[i] == '"':
            break
        i += 1
    try:
        return codecs.decode(html[start:i], 'unicode_escape')
    except Exception:
        return html[start:i]


# --- OKTA Login (HTTP API) ----------------------------------------------------

async def okta_login(
    email: str, amd_password: str, label: str, acc_start: float,
    page=None, gmail_password: str | None = None,
) -> str | None:
    """
    Login via OKTA API (PKCE flow). Returns bearer token.
    If OTP challenge, goes to Gmail to get 6-digit code.
    """
    log(label, acc_start, "Logging in via OKTA API...")
    ua = random.choice(OKTA_UA)
    verifier = _gen_cv()
    headers = {
        "accept": "application/json; okta-version=1.0.0",
        "content-type": "application/json",
        "x-okta-user-agent-extended": "okta-auth-js/6.9.0 okta-signin-widget-6.9.0 okta-hosted",
    }

    async with httpx.AsyncClient(follow_redirects=True, timeout=30) as client:
        client.headers["user-agent"] = ua

        # Step 1: Get stateToken from authorize URL
        try:
            r = await client.get(f"{OKTA}/oauth2/default/v1/authorize", params={
                "client_id": OKTA_CLIENT_ID,
                "redirect_uri": OKTA_REDIRECT,
                "response_type": "code",
                "scope": "openid profile email",
                "state": _gen_rd(),
                "nonce": _gen_rd(),
                "code_challenge": _gen_cc(verifier),
                "code_challenge_method": "S256",
                "response_mode": "query",
            })
        except Exception as e:
            log(label, acc_start, f"OKTA authorize failed: {e}")
            return None

        st = _parse_state_token(r.text)
        if not st:
            log(label, acc_start, "OKTA: stateToken not found")
            return None

        # Step 2: Identify (email + password)
        try:
            r1 = await client.post(f"{OKTA}/idp/idx/identify", json={
                "identifier": email,
                "credentials": {"passcode": amd_password},
                "stateHandle": st,
            }, headers=headers)
            d1 = r1.json()
        except Exception as e:
            log(label, acc_start, f"OKTA identify failed: {e}")
            return None

        # Check if already authenticated (no OTP)
        redir = d1.get("success", {}).get("href", "")
        if not redir:
            # Needs OTP challenge
            sh = d1.get("stateHandle", "")
            if not sh:
                log(label, acc_start, "OKTA login failed (no stateHandle)")
                return None

            # Request email OTP
            try:
                r2 = await client.post(f"{OKTA}/idp/idx/challenge", json={
                    "authenticator": {"id": OKTA_EMAIL_AUTH, "methodType": "email"},
                    "stateHandle": sh,
                }, headers=headers)
                d2 = r2.json()
                sh2 = d2.get("stateHandle", "")
                if not sh2:
                    log(label, acc_start, "OKTA challenge failed")
                    return None
            except Exception as e:
                log(label, acc_start, f"OKTA challenge error: {e}")
                return None

            # Get OTP from Gmail
            if not page or not gmail_password:
                log(label, acc_start, "OKTA OTP required but no Gmail access")
                return None

            log(label, acc_start, "OKTA OTP sent, fetching from Gmail...")
            otp = await get_otp_from_gmail(page, email, gmail_password, label, acc_start)
            if not otp:
                log(label, acc_start, "Could not get OKTA OTP")
                return None
            log(label, acc_start, f"OKTA OTP: {otp}")

            # Submit OTP
            try:
                r3 = await client.post(f"{OKTA}/idp/idx/challenge/answer", json={
                    "credentials": {"passcode": otp},
                    "stateHandle": sh2,
                }, headers=headers)
                redir = r3.json().get("success", {}).get("href", "")
                if not redir:
                    log(label, acc_start, "OKTA OTP answer failed")
                    return None
            except Exception as e:
                log(label, acc_start, f"OKTA answer error: {e}")
                return None

        # Step 3: Follow redirect → get auth code
        try:
            r4 = await client.get(redir, follow_redirects=False)
            loc = r4.headers.get("Location", "")
            code = parse_qs(urlparse(loc).query).get("code", [None])[0]
            if not code:
                log(label, acc_start, "OKTA: no auth code in redirect")
                return None
        except Exception as e:
            log(label, acc_start, f"OKTA redirect failed: {e}")
            return None

        # Step 4: Exchange code for bearer token
        try:
            r5 = await client.post(f"{OKTA}/oauth2/default/v1/token", data={
                "grant_type": "authorization_code",
                "redirect_uri": OKTA_REDIRECT,
                "code": code,
                "code_verifier": verifier,
                "client_id": OKTA_CLIENT_ID,
            }, headers={
                "accept": "application/json",
                "content-type": "application/x-www-form-urlencoded",
            })
            bearer = r5.json().get("access_token", "")
            if bearer:
                log(label, acc_start, "OKTA bearer token obtained")
                return bearer
        except Exception as e:
            log(label, acc_start, f"OKTA token error: {e}")

        log(label, acc_start, "OKTA: no bearer token")
        return None


# --- Get OTP from Gmail -------------------------------------------------------

async def get_otp_from_gmail(
    page, email: str, gmail_password: str, label: str, acc_start: float,
) -> str | None:
    """Login to Gmail and extract 6-digit OTP from account.help@amd.com."""
    log(label, acc_start, "Navigating to Gmail for OTP")
    await page.goto(GMAIL_URL, wait_until="domcontentloaded", timeout=30000)
    await asyncio.sleep(3)

    current_url = page.url
    if "mail.google.com/mail" not in current_url:
        # Login to Gmail
        try:
            await page.wait_for_selector("#identifierId, input[type='email']", timeout=30000)
        except Exception:
            await page.goto("https://accounts.google.com/signin", wait_until="domcontentloaded", timeout=30000)
            await page.wait_for_selector("#identifierId, input[type='email']", timeout=30000)

        await asyncio.sleep(1)
        await page.fill("#identifierId", email)
        await asyncio.sleep(0.5)

        next_btn = page.locator("#identifierNext button")
        await next_btn.first.click()
        await asyncio.sleep(5)

        await page.wait_for_selector("input[type='password']", timeout=30000)
        await asyncio.sleep(1)
        password_input = page.locator("input[type='password']:visible")
        await password_input.fill(gmail_password)
        await asyncio.sleep(0.5)

        pass_next = page.locator("#passwordNext button")
        await pass_next.first.click()
        await asyncio.sleep(5)

        # Handle gaplustos
        deadline = time.time() + 60
        while time.time() < deadline:
            if _stop:
                return None
            current_url = page.url
            if "gaplustos" in current_url:
                await handle_gaplustos(page, label, acc_start)
                await asyncio.sleep(3)
                continue
            if "mail.google.com" in current_url:
                break
            if "myaccount.google.com" in current_url:
                await page.goto(GMAIL_URL, wait_until="domcontentloaded", timeout=30000)
                await asyncio.sleep(3)
                break
            await asyncio.sleep(2)

    # Wait for inbox
    log(label, acc_start, "Waiting for OTP email from AMD")
    await asyncio.sleep(5)

    # Poll for OTP (6-digit from account.help@amd.com)
    poll_deadline = time.time() + 120
    attempt = 0
    while time.time() < poll_deadline:
        if _stop:
            return None
        attempt += 1

        page_text = await page.evaluate("() => document.body.innerText || ''")

        # Look for 6-digit OTP code near AMD context
        # Pattern: "Your one-time verification code is: XXXXXX" or just 6 digits in AMD email context
        match = re.search(r'(?:code|Code|CODE|verification|OTP)[^\d]*?(\d{6})', page_text)
        if match:
            return match.group(1)

        # Broader search: any standalone 6-digit (but filter out phone/zip)
        match = re.search(r'AMD[^\n]*?\b(\d{6})\b', page_text, re.IGNORECASE)
        if match:
            return match.group(1)

        if attempt % 3 == 0:
            log(label, acc_start, f"Polling for OTP email... ({attempt})")
            try:
                await page.reload(wait_until="domcontentloaded", timeout=15000)
            except Exception:
                pass
            await asyncio.sleep(3)

        await asyncio.sleep(5)

    log(label, acc_start, "Could not find OTP in Gmail")
    return None


# --- Submit Digital Ocean Credit Request (Marketo) ----------------------------

async def submit_credit_request(
    page, account: dict, bearer: str, label: str, acc_start: float,
) -> bool:
    """Navigate to DO credit form, fill via Marketo API, submit."""
    log(label, acc_start, "Navigating to Digital Ocean credit form")

    # Use networkidle - Marketo JS loads after DOM via network requests
    await page.goto(CREDIT_URL, wait_until="networkidle", timeout=60000)
    await asyncio.sleep(5)

    # Wait for form elements to be visible
    log(label, acc_start, "Waiting for credit form...")
    try:
        await page.wait_for_selector("input[type='text'], input[type='email']", timeout=30000)
    except Exception:
        await asyncio.sleep(5)

    await asyncio.sleep(3)

    # Build form values
    email = account["email"]
    first = account["first_name"]
    github = account.get("github", email.split("@")[0].replace(".", ""))
    company = account["company"]
    dev_type = random.choice(DEV_TYPES)
    use_case = random.choice(USE_CASES)
    outcome = random.choice(OUTCOMES)

    form_values = {
        "FirstName": first,
        "Email": email,
        "githubHandle": github,
        "company_linkedin_handle__c_lead": "",
        "Country": "ID",
        "PostalCode": str(random.randint(10000, 99999)),
        "Type__c": dev_type,
        "Company": company,
        "Company__c": company,
        "DaScoopComposer__Email_2__c": email,
        "Contact_Sales_Use_Case__c_lead": use_case,
        "technicalteam": random.choice(["No", "Yes, I am a beginner", "Yes, I am an advanced user"]),
        "h100sUseCase": random.choice(["Inference end point only", "Inference", "Finetuning", "Training"]),
        "Desired_Outcome__c": outcome,
        "Marketing_Comments__c": use_case,
    }

    # Try MktoForms2 API first (safe try)
    mkto_available = False
    try:
        mkto_available = await page.evaluate(
            "() => typeof MktoForms2 !== 'undefined' && MktoForms2.allForms && MktoForms2.allForms().length > 0"
        )
    except Exception:
        pass

    if mkto_available:
        log(label, acc_start, "Filling via Marketo API")
        # Set Type first to trigger conditional fields
        await page.evaluate(
            '(v) => { try { MktoForms2.allForms()[0].setValues({"Type__c": v}); } catch(e) {} }',
            dev_type,
        )
        await asyncio.sleep(1)

        # Set all values
        await page.evaluate(
            "(vals) => { try { MktoForms2.allForms()[0].setValues(vals); } catch(e) {} }",
            form_values,
        )
        await asyncio.sleep(1)

        # Fix selects that may not stick
        for sel_id in ["Country", "Type__c", "technicalteam", "h100sUseCase"]:
            val = form_values.get(sel_id, "")
            await page.evaluate(f'''(val) => {{
                const el = document.getElementById("{sel_id}");
                if (el) {{ el.value = val; el.dispatchEvent(new Event("change", {{bubbles: true}})); }}
            }}''', val)
    else:
        log(label, acc_start, "Filling form directly (no Marketo API)")
        # Fill each field via Playwright selectors
        for field_id, value in form_values.items():
            try:
                el = page.locator(f"#{field_id}")
                if await el.count() > 0:
                    tag = await el.evaluate("el => el.tagName.toLowerCase()")
                    if tag == "select":
                        await el.select_option(value)
                    elif tag == "textarea":
                        await el.fill(value)
                    else:
                        await el.fill(value)
            except Exception:
                pass
            await asyncio.sleep(0.2)

    await asyncio.sleep(0.5)
    log(label, acc_start, "Submitting credit request form")

    # Submit: try Marketo API, fallback to button click
    submitted = False
    if mkto_available:
        try:
            await page.evaluate('() => { MktoForms2.allForms()[0].submit(); }')
            submitted = True
        except Exception:
            pass

    if not submitted:
        # Click submit button
        submit_btn = page.locator(
            "button[type='submit'], button:has-text('Submit'), button:has-text('Get Credit'), "
            "button:has-text('Request'), input[type='submit']"
        )
        if await submit_btn.count() > 0:
            await submit_btn.last.click()
            submitted = True
        else:
            # Last resort: click any button
            any_btn = page.locator("button, .btn, .cta")
            if await any_btn.count() > 0:
                await any_btn.last.click()

    # Wait for redirect/result
    try:
        await page.wait_for_url("**/devcloud.amd.com/**", timeout=30000)
        log(label, acc_start, "SUCCESS: Credit request submitted!")
        return True
    except Exception:
        pass

    # Check URL
    current_url = page.url
    if "devcloud" in current_url:
        log(label, acc_start, "SUCCESS: Credit request submitted!")
        return True

    # Check page text for success indicators
    page_text = await page.evaluate("() => document.body.innerText || ''")
    if "thank you" in page_text.lower() or "submitted" in page_text.lower():
        log(label, acc_start, "Credit request submitted (confirmed by text)")
        return True

    log(label, acc_start, f"Credit submission may have failed. URL: {current_url[:80]}")
    return False


# --- Single Attempt -----------------------------------------------------------

async def _run_single_attempt(
    label: str, acc_start: float, account: dict, amd_password: str, headless: bool = True,
    skip_signup: bool = False,
) -> tuple[str, bool, str | None, str | None]:
    """
    Single attempt to register one account.
    Returns: (email, success, error_message, bearer_token)
    """
    email = account["email"]
    log(label, acc_start, "Launching Camoufox browser")

    async with AsyncCamoufox(headless=headless, humanize=True, os=["windows"]) as browser:
        page = await browser.new_page()
        log(label, acc_start, "Browser ready")

        # Step 1: AMD Sign-Up Form (skip if already done in previous attempt)
        if not skip_signup:
            signup_ok = await amd_signup(page, account, label, acc_start)
            if not signup_ok:
                return (email, False, "Sign-up form failed", None)
        else:
            log(label, acc_start, "Skipping signup (already registered)")

        if _stop:
            return (email, False, "Cancelled", None)

        # Step 2: Login to Gmail and get Access Token
        token = await gmail_get_token(page, email, account["gmail_password"], label, acc_start)
        if not token:
            return (email, False, "Could not retrieve token from Gmail", None)

        if _stop:
            return (email, False, "Cancelled", None)

        # Step 3: Go back to AMD activation page and activate
        activate_ok = await amd_activate(page, token, amd_password, label, acc_start)
        if not activate_ok:
            return (email, False, "Activation failed", None)

        if _stop:
            return (email, False, "Cancelled", None)

        # Step 4: Login via OKTA API → get bearer token
        bearer = await okta_login(
            email, amd_password, label, acc_start,
            page=page, gmail_password=account["gmail_password"],
        )
        if not bearer:
            return (email, False, "OKTA login failed", None)

        if _stop:
            return (email, False, "Cancelled", None)

        # Step 5: Submit Digital Ocean credit request
        credit_ok = await submit_credit_request(page, account, bearer, label, acc_start)
        if not credit_ok:
            log(label, acc_start, "WARNING: Credit request may have failed")

        log(label, acc_start, "COMPLETE - Account fully registered!")
        return (email, True, None, bearer)


# --- Process Account (with retry) --------------------------------------------

async def process_account(
    idx: int, account: dict, amd_password: str, headless: bool = True,
) -> tuple[str, bool, str | None, str | None]:
    """Process a single account with retry."""
    email = account["email"]
    label = f"#{idx+1} {email.split('@')[0][:18]}"
    acc_start = time.time()
    log(label, acc_start, "Starting")

    if _stop:
        return (email, False, "Cancelled", None)

    last_error = ""
    signup_done = False
    for attempt in range(MAX_RETRIES + 1):
        if _stop:
            return (email, False, "Cancelled", None)

        if attempt > 0:
            log(label, acc_start, f"Retry {attempt}/{MAX_RETRIES}")
            await asyncio.sleep(5)
            if _stop:
                return (email, False, "Cancelled", None)

        try:
            result = await _run_single_attempt(
                label, acc_start, account, amd_password, headless,
                skip_signup=signup_done,
            )
            return result
        except Exception as e:
            last_error = str(e)
            log(label, acc_start, f"ATTEMPT {attempt+1} FAILED: {last_error[:80]}")

            # If we got past signup before failing, mark it done
            if "Sign-up form failed" not in last_error:
                signup_done = True

            elapsed = time.time() - acc_start
            if elapsed > ACCOUNT_TIMEOUT:
                log(label, acc_start, f"TIMEOUT ({elapsed:.0f}s)")
                break
            if _stop:
                return (email, False, "Cancelled", None)

    log(label, acc_start, f"FAILED after {MAX_RETRIES+1} attempts")
    return (email, False, last_error, None)


# --- Batch Runner -------------------------------------------------------------

async def run_batch(accounts: list[dict], args):
    """Run batch with asyncio.Semaphore - strict N concurrent."""
    semaphore = asyncio.Semaphore(args.workers)

    success_count = 0
    fail_count = 0
    results = []

    # Output files
    success_file = open(args.output, "a", encoding="utf-8")
    failed_file = open(args.failed, "a", encoding="utf-8")

    try:
        async def process_with_semaphore(i: int, account: dict):
            nonlocal success_count, fail_count
            async with semaphore:
                if _stop:
                    fail_count += 1
                    return
                try:
                    email, success, error, bearer = await asyncio.wait_for(
                        process_account(i, account, args.amd_password, args.headless),
                        timeout=ACCOUNT_TIMEOUT,
                    )
                except asyncio.TimeoutError:
                    email = account["email"]
                    label = f"#{i+1} {email.split('@')[0][:18]}"
                    log(label, time.time(), "HARD TIMEOUT - killed")
                    fail_count += 1
                    failed_file.write(f"{email}|TIMEOUT\n")
                    failed_file.flush()
                    return
                except Exception as e:
                    email = account["email"]
                    label = f"#{i+1} {email.split('@')[0][:18]}"
                    log(label, time.time(), f"CRASH: {str(e)[:60]}")
                    fail_count += 1
                    failed_file.write(f"{email}|CRASH:{str(e)[:100]}\n")
                    failed_file.flush()
                    return

                if success:
                    success_file.write(f"{email}:{args.amd_password}:{bearer or 'no-bearer'}\n")
                    success_file.flush()
                    success_count += 1
                else:
                    failed_file.write(f"{email}|{error or 'Unknown'}\n")
                    failed_file.flush()
                    fail_count += 1

        # Create all tasks - semaphore controls concurrency
        tasks = [
            asyncio.create_task(process_with_semaphore(i, account))
            for i, account in enumerate(accounts)
        ]
        await asyncio.gather(*tasks, return_exceptions=True)

    finally:
        success_file.close()
        failed_file.close()

    total_elapsed = time.time() - _start_time
    minutes = int(total_elapsed // 60)
    seconds = int(total_elapsed % 60)
    print(
        f"\nDone! {success_count} success, {fail_count} failed | "
        f"Total time: {minutes}m{seconds}s",
        file=sys.stderr,
    )


# --- Entry Point --------------------------------------------------------------

def main():
    signal.signal(signal.SIGINT, _signal_handler)

    parser = argparse.ArgumentParser(
        description="Bulk AMD Developer Portal registration (Camoufox)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
accounts.txt format (one per line):
  email:gmail_password
  email:gmail_password:company  (optional)

Names are auto-generated using Faker library.

Example:
  prayogauwais@nonamecyber.net:qwertyui
  johndoe@example.com:pass123:Tech Corp
        """,
    )
    parser.add_argument("accounts_file", help="Path to accounts file")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS, help=f"Max concurrent browsers (default: {DEFAULT_WORKERS})")
    parser.add_argument("--amd-password", default=DEFAULT_AMD_PASSWORD, help=f"AMD account password (default: {DEFAULT_AMD_PASSWORD})")
    parser.add_argument("--location", default=DEFAULT_LOCATION, help=f"Location/country (default: {DEFAULT_LOCATION})")
    parser.add_argument("--headless", action="store_true", default=True, help="Run headless (default: True)")
    parser.add_argument("--no-headless", dest="headless", action="store_false", help="Run with visible browser UI")
    parser.add_argument("--output", default="success.txt", help="Output file for successful registrations (default: success.txt)")
    parser.add_argument("--failed", default="failed.txt", help="Output file for failed registrations (default: failed.txt)")
    args = parser.parse_args()

    accounts = read_accounts(args.accounts_file)
    if not accounts:
        print("No valid accounts found in file", file=sys.stderr)
        sys.exit(1)

    print(f"AMD Developer Portal Bulk Registration", file=sys.stderr)
    print(f"Accounts: {len(accounts)} | Workers: {args.workers} | Headless: {args.headless}", file=sys.stderr)
    print(f"AMD Password: {args.amd_password[:3]}*** | Location: {args.location}", file=sys.stderr)
    print("-" * 80, file=sys.stderr)

    asyncio.run(run_batch(accounts, args))


if __name__ == "__main__":
    main()
