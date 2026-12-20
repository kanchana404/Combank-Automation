from selenium import webdriver
from selenium.common.exceptions import (
    ElementClickInterceptedException, ElementNotInteractableException,
    InvalidElementStateException, StaleElementReferenceException, TimeoutException,
)
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
import time
import logging
import os
import json
from dotenv import load_dotenv
from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request as GoogleRequest
from googleapiclient.discovery import build
from pymongo import MongoClient
from pymongo.errors import ConnectionFailure, OperationFailure
from email.utils import parsedate_to_datetime
import re
import base64
import certifi
from datetime import datetime, timezone

# Load environment variables from .env file
load_dotenv(dotenv_path=os.path.join(os.path.dirname(__file__), '.env'))

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="ComBank Digital Scraper", version="1.0.0")

# Google OAuth Configuration (for token refresh)
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")
SCOPES = ['https://www.googleapis.com/auth/gmail.readonly']
TOKEN_FILE = "google_tokens.json"

# MongoDB Configuration
MONGODB_URI = os.getenv("MONGODB_URI", "")
MONGODB_DB_NAME = os.getenv("MONGODB_DB_NAME", "combank_scraper")
MONGODB_COLLECTION_NAME = os.getenv("MONGODB_COLLECTION_NAME", "google_tokens")

# MongoDB connection (lazy initialization)
_mongo_client = None
_mongo_db = None

def get_mongo_client():
    """Get MongoDB client (singleton pattern)"""
    global _mongo_client
    if _mongo_client is None and MONGODB_URI:
        try:
            # Use certifi's CA bundle so TLS verification works on systems
            # (e.g. macOS) whose Python lacks access to the system root certs.
            _mongo_client = MongoClient(
                MONGODB_URI,
                serverSelectionTimeoutMS=5000,
                tlsCAFile=certifi.where()
            )
            # Test connection
            _mongo_client.admin.command('ping')
            logger.info("MongoDB connection established")
        except ConnectionFailure as e:
            logger.error(f"MongoDB connection failed: {str(e)}")
            _mongo_client = None
    return _mongo_client

def get_mongo_db():
    """Get MongoDB database"""
    global _mongo_db
    client = get_mongo_client()
    if client is not None and _mongo_db is None:
        _mongo_db = client[MONGODB_DB_NAME]
    return _mongo_db

class LoginRequest(BaseModel):
    username: str
    password: str
    headless: bool = True  # Default to headless, set False for testing

# Helper functions for Google OAuth
def save_tokens(credentials: Credentials):
    """Save credentials to MongoDB (primary) and file (backup)"""
    token_data = {
        'access_token': credentials.token,
        'refresh_token': credentials.refresh_token,
        'token_uri': credentials.token_uri,
        'client_id': credentials.client_id,
        'client_secret': credentials.client_secret,
        'scopes': credentials.scopes,
        'updated_at': datetime.now(timezone.utc).isoformat()
    }
    
    # Save to MongoDB (primary)
    db = get_mongo_db()
    if db is not None:
        try:
            collection = db[MONGODB_COLLECTION_NAME]
            # Upsert: update if exists, insert if not
            collection.update_one(
                {'_id': 'google_oauth_tokens'},
                {'$set': token_data},
                upsert=True
            )
            logger.info("Tokens saved to MongoDB successfully")
        except Exception as e:
            logger.error(f"Error saving tokens to MongoDB: {str(e)}")
    
    # Save to file as backup
    try:
        file_token_data = {
            'token': credentials.token,
            'refresh_token': credentials.refresh_token,
            'token_uri': credentials.token_uri,
            'client_id': credentials.client_id,
            'client_secret': credentials.client_secret,
            'scopes': credentials.scopes
        }
        with open(TOKEN_FILE, 'w') as f:
            json.dump(file_token_data, f)
        logger.info("Tokens saved to file (backup) successfully")
    except Exception as e:
        logger.warning(f"Error saving tokens to file: {str(e)}")

def load_tokens():
    """Load credentials from MongoDB (primary), environment variables, or file (fallback)"""
    # Priority 1: MongoDB
    db = get_mongo_db()
    if db is not None:
        try:
            collection = db[MONGODB_COLLECTION_NAME]
            token_doc = collection.find_one({'_id': 'google_oauth_tokens'})
            if token_doc:
                logger.info("Loading tokens from MongoDB")
                credentials = Credentials(
                    token=token_doc.get('access_token') or token_doc.get('token'),
                    refresh_token=token_doc.get('refresh_token'),
                    token_uri=token_doc.get('token_uri', 'https://oauth2.googleapis.com/token'),
                    client_id=token_doc.get('client_id', GOOGLE_CLIENT_ID),
                    client_secret=token_doc.get('client_secret', GOOGLE_CLIENT_SECRET),
                    scopes=token_doc.get('scopes', SCOPES)
                )
                return credentials
        except Exception as e:
            logger.warning(f"Error loading tokens from MongoDB: {str(e)}")
    
    # Priority 2: Environment variables
    env_token = os.getenv("GOOGLE_ACCESS_TOKEN")
    env_refresh_token = os.getenv("GOOGLE_REFRESH_TOKEN")
    
    if env_token and env_refresh_token:
        logger.info("Loading tokens from environment variables")
        try:
            credentials = Credentials(
                token=env_token,
                refresh_token=env_refresh_token,
                token_uri="https://oauth2.googleapis.com/token",
                client_id=GOOGLE_CLIENT_ID,
                client_secret=GOOGLE_CLIENT_SECRET,
                scopes=SCOPES
            )
            return credentials
        except Exception as e:
            logger.error(f"Error loading tokens from environment: {str(e)}")
    
    # Priority 3: File (fallback)
    if os.path.exists(TOKEN_FILE):
        try:
            logger.info("Loading tokens from file")
            with open(TOKEN_FILE, 'r') as f:
                token_data = json.load(f)
            credentials = Credentials(
                token=token_data.get('token') or token_data.get('access_token'),
                refresh_token=token_data.get('refresh_token'),
                token_uri=token_data.get('token_uri', 'https://oauth2.googleapis.com/token'),
                client_id=token_data.get('client_id', GOOGLE_CLIENT_ID),
                client_secret=token_data.get('client_secret', GOOGLE_CLIENT_SECRET),
                scopes=token_data.get('scopes', SCOPES)
            )
            return credentials
        except Exception as e:
            logger.error(f"Error loading tokens from file: {str(e)}")
    
    return None

def get_gmail_service():
    """Get Gmail service using stored credentials (auto-refreshes and saves to MongoDB)"""
    credentials = load_tokens()
    if not credentials:
        raise HTTPException(status_code=401, detail="No credentials found. Please authenticate first.")
    
    # Refresh token if expired and save back to MongoDB
    if credentials.expired and credentials.refresh_token:
        logger.info("Access token expired, refreshing...")
        try:
            credentials.refresh(GoogleRequest())
            save_tokens(credentials)  # Save refreshed tokens to MongoDB
            logger.info("Token refreshed and saved to MongoDB")
        except Exception as e:
            logger.error(f"Error refreshing token: {str(e)}")
            raise HTTPException(status_code=401, detail=f"Token refresh failed: {str(e)}")
    
    service = build('gmail', 'v1', credentials=credentials)
    return service

def clean_html_text(html_text):
    """Clean HTML text to extract only readable content"""
    import re
    
    # Remove script and style tags with their content
    html_text = re.sub(r'<script[^>]*>.*?</script>', '', html_text, flags=re.DOTALL | re.IGNORECASE)
    html_text = re.sub(r'<style[^>]*>.*?</style>', '', html_text, flags=re.DOTALL | re.IGNORECASE)
    
    # Remove HTML comments
    html_text = re.sub(r'<!--.*?-->', '', html_text, flags=re.DOTALL)
    
    # Replace common HTML entities
    html_text = html_text.replace('&nbsp;', ' ')
    html_text = html_text.replace('&amp;', '&')
    html_text = html_text.replace('&lt;', '<')
    html_text = html_text.replace('&gt;', '>')
    html_text = html_text.replace('&quot;', '"')
    html_text = html_text.replace('&#39;', "'")
    
    # Remove all HTML tags
    html_text = re.sub(r'<[^>]+>', '', html_text)
    
    # Clean up whitespace - replace multiple spaces/newlines with single space
    html_text = re.sub(r'\s+', ' ', html_text)
    
    # Remove leading/trailing whitespace from each line
    lines = [line.strip() for line in html_text.split('\n') if line.strip()]
    
    # Join lines and clean up
    cleaned = '\n'.join(lines)
    
    # Remove excessive blank lines
    cleaned = re.sub(r'\n{3,}', '\n\n', cleaned)
    
    return cleaned.strip()

def extract_email_body(message_payload):
    """Extract email body from message payload (handles both plain text and HTML)"""
    body = ''
    html_body = ''
    
    def extract_from_part(part):
        nonlocal body, html_body
        if part.get('mimeType') == 'text/plain':
            data = part.get('body', {}).get('data')
            if data:
                body = base64.urlsafe_b64decode(data).decode('utf-8')
        elif part.get('mimeType') == 'text/html':
            data = part.get('body', {}).get('data')
            if data:
                html_body = base64.urlsafe_b64decode(data).decode('utf-8')
        
        # Recursively check nested parts
        if 'parts' in part:
            for subpart in part['parts']:
                extract_from_part(subpart)
    
    if 'parts' in message_payload:
        for part in message_payload['parts']:
            extract_from_part(part)
    else:
        if message_payload.get('mimeType') == 'text/plain':
            data = message_payload.get('body', {}).get('data')
            if data:
                body = base64.urlsafe_b64decode(data).decode('utf-8')
        elif message_payload.get('mimeType') == 'text/html':
            data = message_payload.get('body', {}).get('data')
            if data:
                html_body = base64.urlsafe_b64decode(data).decode('utf-8')
    
    # Return plain text if available, otherwise return cleaned HTML
    if body:
        return body.strip()
    elif html_body:
        return clean_html_text(html_body)
    return ''

def get_combank_otp():
    """Get OTP from latest ComBank email"""
    try:
        service = get_gmail_service()
        
        # Search for ComBank emails - get more to ensure we find the latest
        results = service.users().messages().list(
            userId='me',
            maxResults=10,
            q='from:combank OR from:combankdigital OR from:Commercial_bk@combank.net OR subject:OTP OR subject:"One-Time Password"'
        ).execute()
        
        messages = results.get('messages', [])
        
        if not messages:
            logger.warning("No ComBank emails found")
            return None
        
        # Get full message details and sort by date (newest first)
        combank_emails = []
        for msg in messages:
            message = service.users().messages().get(userId='me', id=msg['id'], format='full').execute()
            
            # Get email headers
            headers = message['payload'].get('headers', [])
            subject = next((h['value'] for h in headers if h['name'] == 'Subject'), '')
            sender = next((h['value'] for h in headers if h['name'] == 'From'), '')
            date_str = next((h['value'] for h in headers if h['name'] == 'Date'), '')
            
            # Check if it's from ComBank
            if 'combank' not in sender.lower() and 'combank' not in subject.lower():
                continue
            
            # Extract body
            body = extract_email_body(message['payload'])
            
            # Extract OTP (6-digit number)
            otp_pattern = r'\b\d{6}\b'
            otp_matches = re.findall(otp_pattern, body)
            
            if otp_matches:
                # Parse date for sorting
                try:
                    date_obj = parsedate_to_datetime(date_str)
                except:
                    date_obj = datetime.now(timezone.utc)
                
                combank_emails.append({
                    'date': date_obj,
                    'otp': otp_matches[0],
                    'subject': subject,
                    'sender': sender
                })
        
        if not combank_emails:
            logger.warning("No OTP found in ComBank emails")
            return None
        
        # Sort by date (newest first) and return the latest OTP
        combank_emails.sort(key=lambda x: x['date'], reverse=True)
        latest_email = combank_emails[0]
        otp = latest_email['otp']
        
        logger.info("OTP email found")
        return otp
        
    except Exception as e:
        logger.error(f"Error getting OTP: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Error retrieving OTP: {str(e)}")

def get_chrome_options(headless=True):
    """Use normal Chrome defaults, with only the container requirements."""
    chrome_options = Options()
    if headless:
        chrome_options.add_argument("--headless=new")
    chrome_options.add_argument("--window-size=1280,720")
    if hasattr(os, "geteuid") and os.geteuid() == 0:  # Chrome runs as root in the Railway image.
        chrome_options.add_argument("--no-sandbox")
    chrome_options.add_argument("--disable-dev-shm-usage")
    return chrome_options


def dismiss_preferred_browser_modal(driver):
    """Click OK on the 'Preferred browser' modal. It opens on top of the other
    dialogs (e.g. 'active session') and blocks clicks on them until closed."""
    try:
        for modal in driver.find_elements(By.CSS_SELECTOR, 'div.ui-dialog[role="dialog"]'):
            if not modal.is_displayed() or 'preferred browser' not in modal.text.lower():
                continue
            ok_btn = modal.find_element(By.CSS_SELECTOR, 'a.submit-confirmation')
            try:
                ok_btn.click()
            except Exception:
                driver.execute_script("arguments[0].click();", ok_btn)
            logger.info("✅ Closed 'Preferred browser' modal")
            time.sleep(2)
            return True
    except Exception as e:
        logger.warning(f"Error closing preferred browser modal: {str(e)}")
    return False

def check_and_handle_active_session_modal(driver, wait):
    """Check for 'active session' modal and close it. Returns True only if modal was found and requires retry."""
    # The 'Preferred browser' modal sits on top of the 'active session' one
    dismiss_preferred_browser_modal(driver)
    try:
        # First check page source for "active session" text (quick check)
        try:
            page_text = driver.page_source.lower()
            if 'active session' not in page_text and 'already active' not in page_text and 'detected an already' not in page_text:
                return False  # No active session text, no need to check further
        except:
            pass  # If we can't check page source, continue with element search
        
        # Look for the specific "active session" modal
        modal_selectors = [
            'div.ui-dialog[role="dialog"]',
            'div[role="dialog"].ui-dialog'
        ]
        
        for selector in modal_selectors:
            try:
                modals = driver.find_elements(By.CSS_SELECTOR, selector)
                for modal in modals:
                    if modal.is_displayed():
                        # Check if it contains "active session" text
                        try:
                            modal_text = modal.text.lower()
                        except:
                            modal_text = ""
                        
                        if 'active session' in modal_text or 'already active' in modal_text:
                            logger.info("⚠️ Detected 'active session' modal - closing it...")
                            
                            # Try to find and click the OK button
                            ok_button_selectors = [
                                'a.button.small.close-dialog',  # Primary selector from the HTML
                                'a.close-dialog',
                                '.close-dialog',
                                'a.button.small',
                                'a[class*="close-dialog"]'
                            ]
                            
                            clicked = False
                            for ok_sel in ok_button_selectors:
                                try:
                                    # Try finding in modal first
                                    ok_btn = modal.find_element(By.CSS_SELECTOR, ok_sel)
                                    if ok_btn.is_displayed():
                                        wait.until(EC.element_to_be_clickable(ok_btn))
                                        ok_btn.click()
                                        logger.info(f"✅ Clicked OK button in active session modal using: {ok_sel}")
                                        time.sleep(3)  # Wait for modal to close
                                        clicked = True
                                        break
                                except:
                                    continue
                            
                            # If not found in modal, try in entire page
                            if not clicked:
                                try:
                                    ok_btn = driver.find_element(By.CSS_SELECTOR, 'a.button.small.close-dialog')
                                    if ok_btn.is_displayed():
                                        wait.until(EC.element_to_be_clickable(ok_btn))
                                        ok_btn.click()
                                        logger.info("✅ Clicked OK button (found in page)")
                                        time.sleep(3)
                                        clicked = True
                                except:
                                    pass
                            
                            # Try XPath for OK button
                            if not clicked:
                                try:
                                    ok_btn = driver.find_element(By.XPATH, "//a[contains(@class, 'close-dialog') and contains(text(), 'OK')]")
                                    if ok_btn.is_displayed():
                                        ok_btn.click()
                                        logger.info("✅ Clicked OK button using XPath")
                                        time.sleep(3)
                                        clicked = True
                                except:
                                    pass
                            
                            if clicked:
                                # Verify modal is closed
                                time.sleep(2)
                                try:
                                    if not modal.is_displayed():
                                        logger.info("✅ Active session modal closed successfully - continuing without retry")
                                        return False  # Modal closed successfully, no retry needed
                                except:
                                    logger.info("✅ Active session modal closed (element no longer accessible) - continuing without retry")
                                    return False  # Modal closed, no retry needed
                            
                            # If we couldn't close it, return True to trigger retry
                            if not clicked:
                                logger.warning("⚠️ Active session modal found but could not close - will retry")
                                return True
                            
                            return False  # Modal was handled, no retry needed
            except:
                continue
        
        return False  # No modal found, no retry needed
    except Exception as e:
        logger.warning(f"Error checking for active session modal: {str(e)}")
        return False  # Error checking, don't retry

def get_account_numbers_from_dropdown(driver):
    """Read all account numbers from the account selector dropdown on the
    account details page. Masked card numbers (containing '*') are ignored,
    so only real savings/current accounts are returned."""
    account_numbers = []
    try:
        items = driver.find_elements(
            By.CSS_SELECTOR,
            'div[name="account"] ul.drop-down-list li span.ng-binding'
        )
        for item in items:
            try:
                # The dropdown list is display:none until opened, so .text returns
                # empty for the hidden items. textContent reads it regardless.
                text = (item.get_attribute('textContent') or "").strip()
            except:
                text = ""
            # Skip empty values and masked debit/credit cards (e.g. 421689******1004)
            if text and '*' not in text and text not in account_numbers:
                account_numbers.append(text)
    except Exception as e:
        logger.warning(f"Could not read account numbers from dropdown: {str(e)}")
    return account_numbers


def select_account_in_dropdown(driver, wait, account_number):
    """Open the account selector dropdown and pick the given account number.
    Returns True if the account was selected."""
    try:
        # Open the dropdown by clicking its label
        label = driver.find_element(
            By.CSS_SELECTOR, 'div[name="account"] .drop-down-label'
        )
        try:
            wait.until(EC.element_to_be_clickable(label))
            label.click()
        except:
            driver.execute_script("arguments[0].click();", label)
        time.sleep(1)

        # Click the list item whose span text matches the account number
        item = driver.find_element(
            By.XPATH,
            f'//div[@name="account"]//ul[contains(@class,"drop-down-list")]'
            f'/li[.//span[normalize-space(text())="{account_number}"]]'
        )
        try:
            wait.until(EC.element_to_be_clickable(item))
            item.click()
        except:
            driver.execute_script("arguments[0].click();", item)
        logger.info("Selected account from dropdown")
        time.sleep(5)  # Wait for the panel and transaction table to reload
        return True
    except Exception as e:
        logger.warning("Could not select account: %s", type(e).__name__)
        return False


def extract_panel_balances(driver):
    """Extract available balance, current balance and total holds from the
    account detail panel of the currently selected account."""
    available_balance = "Not found"
    current_balance = "Not found"
    total_holds = "Not found"

    # Available balance
    try:
        el = driver.find_element(
            By.XPATH, '//span[contains(text(),"Available Balance")]/parent::li/strong'
        )
        available_balance = el.text
    except:
        try:
            el = driver.find_element(
                By.CSS_SELECTOR, 'strong.amount-0.credits.ng-binding'
            )
            available_balance = el.text
        except:
            pass

    # Current balance
    try:
        el = driver.find_element(
            By.XPATH, '//span[contains(text(),"Current Balance")]/parent::li/strong'
        )
        current_balance = el.text
    except:
        try:
            el = driver.find_element(
                By.XPATH,
                '//span[translate(text(),"CURRENT BALANCE","current balance")="current balance"]/parent::li/strong'
            )
            current_balance = el.text
        except:
            pass

    # Total holds
    try:
        el = driver.find_element(
            By.XPATH, '//li[contains(@class,"last") and contains(.,"Total Holds")]/strong'
        )
        total_holds = el.text
    except:
        try:
            el = driver.find_element(
                By.XPATH, '//li[contains(.,"Total Holds")]/strong'
            )
            total_holds = el.text
        except:
            try:
                el = driver.find_element(
                    By.CSS_SELECTOR, 'li[ng-if*="holdAmount"] strong'
                )
                total_holds = el.text
            except:
                pass

    return available_balance, current_balance, total_holds


def extract_transactions(driver):
    """Extract the transaction list of the currently selected account."""
    transactions = []
    try:
        transaction_rows = driver.find_elements(
            By.CSS_SELECTOR, 'tbody tr[ng-repeat*="transaction"]'
        )
        for row in transaction_rows:
            try:
                type_element = row.find_element(By.CSS_SELECTOR, 'td span.arrow.icon')
                transaction_type = type_element.text.strip()

                date_element = row.find_element(By.CSS_SELECTOR, 'td:nth-of-type(2)')
                date = date_element.text.strip()

                description_element = row.find_element(
                    By.CSS_SELECTOR, 'td:nth-of-type(3) div.no-border'
                )
                description = description_element.text.strip()

                amount_element = row.find_element(By.CSS_SELECTOR, 'td.amount')
                amount = amount_element.text.strip()

                available_balance = None
                try:
                    balance_element = row.find_element(By.CSS_SELECTOR, 'td.amount.ng-scope')
                    available_balance = balance_element.text.strip()
                except:
                    pass

                extra_details = None
                try:
                    extra_div = row.find_element(
                        By.CSS_SELECTOR, 'div.extra.no-border.hidden-value'
                    )
                    extra_details = extra_div.text.strip()
                except:
                    pass

                transactions.append({
                    'type': transaction_type,
                    'date': date,
                    'description': description,
                    'amount': amount,
                    'available_balance': available_balance,
                    'extra_details': extra_details
                })
            except Exception:
                continue
    except Exception:
        pass
    return transactions


# Angular can render more than one input while it replaces a login step.
# Scope all lookups to the form; a generic ng-model selector can match an
# unrelated control before the username field is ready.
USERNAME_FIELD = (
    '#login-form [textbox-id="username"] input[name="innerInput"][type="text"], '
    '#login-form [ng-model="wrapper.username"] input[type="text"], '
    '#login-form input[type="text"][placeholder="Username"]'
)
PASSWORD_FIELD = '#login-form input[type="password"]'
CONTINUE_BUTTON = '#login-form input[type="submit"][value="Continue"]'
LOGIN_BUTTON = '#login-form input[type="submit"][value="Login"]'


class BankLoginPageUnavailable(Exception):
    """The public sign-in page failed before the bank could check credentials."""


def _login_page_state(driver, button_selector):
    """Observe readiness without reading any credential values or closing dialogs."""
    return driver.execute_script("""
        const visible = el => el.getClientRects().length &&
            getComputedStyle(el).visibility !== 'hidden';
        const anyVisible = selector => [...document.querySelectorAll(selector)].some(visible);
        const submit = anyVisible(arguments[0]);
        const dialog = anyVisible('[role="dialog"]');
        const spinner = anyVisible('.modal-overlay');
        const untranslated = [...document.querySelectorAll(
            '#login-form input[type="submit"], #login-form input[type="text"]'
        )].some(el => visible(el) && (el.type === 'submit' ? el.value : el.placeholder)
            .startsWith('message.'));
        const refused = performance.getEntriesByType('resource').some(r => {
            if (r.responseStatus !== 403) return false;
            const url = new URL(r.name);
            return url.origin === location.origin && (
                url.pathname === '/messages/ApplicationResources.properties' ||
                url.pathname.startsWith('/eBankingRest/api/v1/public/') ||
                url.pathname === '/eBankingRest/api/v1/logout/implicit'
            );
        });
        return {submit, dialog, spinner, untranslated, refused};
    """, button_selector)


def _login_control(driver, selector):
    """Resolve the current, unobstructed control on each wait poll."""
    for control in driver.find_elements(By.CSS_SELECTOR, selector):
        try:
            if not control.is_displayed() or not control.is_enabled():
                continue
            if driver.execute_script("""
                const field = arguments[0];
                if (field.readOnly || field.closest('[inert], [aria-hidden="true"]')) return false;
                const box = field.getBoundingClientRect();
                return document.elementFromPoint(box.x + box.width / 2,
                                                 box.y + box.height / 2) === field;
            """, control):
                return control
        except StaleElementReferenceException:
            continue
    return None


def _fill_login_step(driver, field_selector, button_selector, value, step, timeout=25):
    """Retry only DOM interaction. A submitted login must never be replayed here."""
    def fill_and_find_button(browser):
        try:
            # The submit control may be disabled until typing starts. Require
            # its label to load first, then require it to be enabled below.
            state = _login_page_state(browser, button_selector)
            if state["dialog"] or state["spinner"] or state["untranslated"] or not state["submit"]:
                return False
            field = _login_control(browser, field_selector)
            if field is None:
                return False
            if field.get_property("value") != value:
                field.click()
                if field.get_property("value"):
                    field.clear()
                if not field.get_property("value"):
                    field.send_keys(value)
            if field.get_property("value") != value:
                return False
            button = _login_control(browser, button_selector)
            if button is None or field.get_property("value") != value:
                return False
            return button
        except (StaleElementReferenceException, ElementNotInteractableException,
                ElementClickInterceptedException, InvalidElementStateException):
            return False

    try:
        return WebDriverWait(driver, timeout, poll_frequency=0.35).until(fill_and_find_button)
    except TimeoutException:
        state = _login_page_state(driver, button_selector)
        # Ignore incidental failures such as a blocked analytics request.
        # Give transient loading states the full wait to resolve.
        if (step == "username" and state["refused"] and state["untranslated"]
                and (state["dialog"] or state["spinner"])):
            logger.warning("ComBank refused public login resources (HTTP 403); sign-in stopped.")
            raise BankLoginPageUnavailable(
                "ComBank denied resources needed to load the sign-in page."
            ) from None
        # Only log counts and HTTP status codes. Never log form values or URLs.
        diagnostics = driver.execute_script("""
            return {
                fields: document.querySelectorAll(arguments[0]).length,
                buttons: document.querySelectorAll(arguments[1]).length,
                dialogs: [...document.querySelectorAll('[role="dialog"]')]
                    .filter(e => e.getClientRects().length > 0).length,
                failedResources: [...new Set(performance.getEntriesByType('resource')
                    .filter(r => r.responseStatus >= 400 && new URL(r.name).origin === location.origin)
                    .map(r => r.responseStatus))]
            };
        """, field_selector, button_selector)
        logger.warning("Login step %s unavailable: %s", step, diagnostics)
        raise TimeoutException(f"Bank {step} step was not ready for input or submission") from None


def scrape_account_data(username: str, password: str, headless: bool = True, retry_count: int = 0):
    """Scrape account balance and transaction data with retry for active session modal"""
    driver = None
    max_retries = 2  # Maximum number of retries for active session modal
    try:
        logger.info(f"Starting scraper... (headless={headless})")
        # Initialize Chrome driver
        chrome_options = get_chrome_options(headless=headless)
        logger.info("Initializing Chrome driver...")
        try:
            driver = webdriver.Chrome(options=chrome_options)
            logger.info("Chrome driver initialized successfully")
            
            # Verify Chrome and ChromeDriver versions
            try:
                chrome_version = driver.capabilities.get('browserVersion', 'Unknown')
                chromedriver_version = driver.capabilities.get('chrome', {}).get('chromedriverVersion', 'Unknown')
                logger.info(f"Chrome version: {chrome_version}, ChromeDriver version: {chromedriver_version}")
            except:
                pass
        except Exception as chrome_error:
            error_detail = str(chrome_error)
            if hasattr(chrome_error, 'msg'):
                error_detail = chrome_error.msg
            logger.error(f"Failed to initialize Chrome driver: {error_detail}", exc_info=True)
            raise Exception(f"Chrome driver initialization failed: {error_detail}")
        
        # Open the URL
        url = "https://www.combankdigital.com/"
        logger.info(f"Opening URL: {url}")
        try:
            driver.get(url)
            logger.info("Page loaded successfully")
        except Exception as page_error:
            logger.error(f"Failed to load page: {str(page_error)}", exc_info=True)
            raise Exception(f"Failed to load page: {str(page_error)}")
        
        # Wait for the page to load
        wait = WebDriverWait(driver, 10)
        logger.info("Waiting for page elements...")
        
        _fill_login_step(driver, USERNAME_FIELD, CONTINUE_BUTTON, username, "username").click()
        logger.info("Username step submitted, waiting for password form")
        _fill_login_step(driver, PASSWORD_FIELD, LOGIN_BUTTON, password, "password").click()
        logger.info("Login button clicked, waiting for OTP email...")
        time.sleep(5)  # Wait a bit for the page to process
        
        # Check for active session modal immediately after login click (only on first attempt)
        if retry_count == 0:  # Only check on first attempt to avoid infinite loops
            try:
                active_session_detected = check_and_handle_active_session_modal(driver, wait)
                if active_session_detected:
                    logger.info("Active session modal detected and could not be closed. Retrying login process...")
                    if retry_count < max_retries:
                        # Safely close driver and retry
                        try:
                            driver.quit()
                        except:
                            pass
                        time.sleep(3)  # Wait a bit longer before retry
                        logger.info(f"Retrying scrape (attempt {retry_count + 1}/{max_retries})...")
                        return scrape_account_data(username, password, headless, retry_count + 1)
                    else:
                        raise Exception("Active session modal appeared multiple times. Please wait a few minutes and try again.")
            except Exception as modal_error:
                # If checking modal fails, check if we should retry
                if 'InvalidSessionIdException' in str(type(modal_error).__name__) or 'invalid session' in str(modal_error).lower():
                    logger.warning("Driver session invalid while checking modal. Retrying...")
                    if retry_count < max_retries:
                        try:
                            driver.quit()
                        except:
                            pass
                        time.sleep(3)
                        logger.info(f"Retrying scrape due to session error (attempt {retry_count + 1}/{max_retries})...")
                        return scrape_account_data(username, password, headless, retry_count + 1)
                # If it's not a session error, continue (modal check is optional)
                logger.warning(f"Error checking modal (non-critical): {str(modal_error)}")
        
        logger.info("Waiting 20 seconds for OTP email to arrive...")
        time.sleep(20)

        # Angular can replace the form after Login. Look up the current
        # OTP input here rather than keeping a reference from the prior step.
        otp_input = None
        otp_selectors = [
            'input[type="text"][placeholder="OTP"]',
            'input[type="text"][placeholder*="OTP"]',
            'input.field.textarea-non-bold[placeholder="OTP"]',
            'input[autocomplete="one-time-code"][placeholder="OTP"]',
            'input[ng-model*="ngModel"][placeholder="OTP"]'
        ]
        for selector in otp_selectors:
            otp_input = _login_control(driver, selector)
            if otp_input is not None:
                break

        # Handle OTP verification
        if otp_input and otp_input.is_displayed():
            logger.info("OTP input field found, retrieving OTP from Gmail...")
            
            # Get OTP from Gmail (latest ComBank email)
            otp = get_combank_otp()
            
            if not otp:
                # Try again after a short wait
                logger.info("OTP not found, waiting 10 more seconds and retrying...")
                time.sleep(10)
                otp = get_combank_otp()
            
            if otp:
                logger.info("OTP retrieved from Gmail")
                # Enter OTP
                wait.until(EC.element_to_be_clickable(otp_input))
                otp_input.clear()
                otp_input.send_keys(otp)
                time.sleep(2)
                
                # Find and click Login button again (after OTP entry)
                login_button_after_otp = None
                try:
                    login_button_after_otp = wait.until(
                        EC.element_to_be_clickable((By.CSS_SELECTOR, 'input[type="submit"][value="Login"]'))
                    )
                except:
                    try:
                        login_button_after_otp = wait.until(
                            EC.element_to_be_clickable((By.CSS_SELECTOR, 'input.button.small[value="Login"]'))
                        )
                    except:
                        try:
                            login_button_after_otp = wait.until(
                                EC.element_to_be_clickable((By.CSS_SELECTOR, 'input.button[type="submit"][value="Login"]'))
                            )
                        except:
                            # Try to find any submit button
                            login_button_after_otp = driver.find_element(By.CSS_SELECTOR, 'input[type="submit"]')
                
                if login_button_after_otp:
                    login_button_after_otp.click()
                    logger.info("Login button clicked after OTP entry, waiting for authentication...")
                    time.sleep(5)
                    
                    # Check for active session modal after OTP login and close it if present
                    # After closing, we continue scraping (no retry needed - user is already logged in)
                    logger.info("Checking for active session modal after OTP login...")
                    try:
                        modal_needs_retry = check_and_handle_active_session_modal(driver, wait)
                        if modal_needs_retry:
                            # Only retry if modal was found but couldn't be closed
                            logger.warning("Active session modal found but could not be closed. Retrying...")
                            if retry_count < max_retries:
                                try:
                                    driver.quit()
                                except:
                                    pass
                                time.sleep(3)
                                logger.info(f"Retrying scrape (attempt {retry_count + 1}/{max_retries})...")
                                return scrape_account_data(username, password, headless, retry_count + 1)
                        else:
                            # Modal was closed successfully or not found - continue with scraping
                            logger.info("✅ Active session modal handled (closed or not present). Continuing with data extraction...")
                    except Exception as modal_error:
                        # If checking modal fails (driver might be closed), check if we should retry
                        if 'InvalidSessionIdException' in str(type(modal_error).__name__) or 'invalid session' in str(modal_error).lower():
                            logger.warning("Driver session invalid while checking modal. This might indicate browser crash.")
                            if retry_count < max_retries:
                                try:
                                    driver.quit()
                                except:
                                    pass
                                time.sleep(3)
                                logger.info(f"Retrying scrape due to session error (attempt {retry_count + 1}/{max_retries})...")
                                return scrape_account_data(username, password, headless, retry_count + 1)
                        # If it's not a session error, just log and continue (modal check is optional)
                        logger.warning(f"Error checking modal (non-critical): {str(modal_error)}")
                    
                    time.sleep(3)  # Brief wait after modal check before proceeding
                    logger.info("Proceeding to scrape account data...")
                else:
                    logger.warning("OTP entered but login button not found")
            else:
                raise Exception("Could not retrieve OTP from Gmail. Please ensure Gmail OAuth is configured and OTP email has arrived.")
        else:
            logger.warning("OTP input field not found - may not be required or page structure changed")
        
        # Check for active session modal one more time before proceeding and close it if present
        # After closing, we continue scraping (no retry - user should be logged in by now)
        try:
            check_and_handle_active_session_modal(driver, wait)
            logger.info("Final modal check completed, proceeding to data extraction...")
        except Exception as modal_check_error:
            # If checking modal fails due to session error, retry
            if 'InvalidSessionIdException' in str(type(modal_check_error).__name__) or 'invalid session' in str(modal_check_error).lower():
                logger.warning("Session invalid while checking modal. Retrying...")
                if retry_count < max_retries:
                    try:
                        driver.quit()
                    except:
                        pass
                    time.sleep(3)
                    return scrape_account_data(username, password, headless, retry_count + 1)
            # Otherwise, just log and continue (modal check is optional)
            logger.warning(f"Error checking modal (non-critical): {str(modal_check_error)}")
        
        # Check for modals/dialogs and close them (including "active session" modal)
        def close_modal_if_present():
            """Close any modal dialog that appears, especially 'active session' modal"""
            dismiss_preferred_browser_modal(driver)
            try:
                # Check page source for "active session" text
                page_text = driver.page_source.lower()
                if 'active session' in page_text or 'already active' in page_text or 'detected an already' in page_text:
                    logger.info("Detected 'active session' modal in page, attempting to close...")
                
                # Look for modal dialogs with multiple selectors
                modal_selectors = [
                    'div.ui-dialog[role="dialog"]',
                    'div[role="dialog"]',
                    '.ui-dialog',
                    '.modal',
                    'div.dialog',
                    'div[class*="dialog"]',
                    'div[class*="modal"]'
                ]
                
                modal_found = False
                for selector in modal_selectors:
                    try:
                        modals = driver.find_elements(By.CSS_SELECTOR, selector)
                        for modal in modals:
                            if modal.is_displayed():
                                modal_found = True
                                
                                # Check modal text content
                                try:
                                    modal_text = modal.text.lower()
                                    logger.info(f"Closing modal with text: {' '.join(modal.text.split())[:300]!r}")
                                    if 'active session' in modal_text or 'already active' in modal_text:
                                        logger.info("Found 'active session' modal, closing it...")
                                except:
                                    pass
                                
                                # Try multiple ways to close the modal
                                close_selectors = [
                                    'a.button.small.close-dialog',
                                    'button.ui-dialog-titlebar-close',
                                    'a[class*="close"]',
                                    'button[class*="close"]',
                                    'input[value="OK"]',
                                    'input[value="Ok"]',
                                    '.ui-dialog-titlebar-close',
                                    '[aria-label="Close"]',
                                    'button[type="button"]',
                                    'a.button'
                                ]
                                
                                closed = False
                                for close_sel in close_selectors:
                                    try:
                                        close_btn = modal.find_element(By.CSS_SELECTOR, close_sel)
                                        if close_btn.is_displayed():
                                            close_btn.click()
                                            logger.info(f"Modal closed using selector: {close_sel}")
                                            time.sleep(2)
                                            closed = True
                                            break
                                    except:
                                        continue
                                
                                # Try finding OK/Close button in the modal by text
                                if not closed:
                                    try:
                                        # Look for buttons/links with OK, Close, or similar text
                                        ok_xpath = ".//button[contains(translate(text(), 'OK', 'ok'), 'ok')] | .//a[contains(translate(text(), 'OK', 'ok'), 'ok')] | .//input[@value='OK' or @value='Ok']"
                                        ok_buttons = modal.find_elements(By.XPATH, ok_xpath)
                                        for btn in ok_buttons:
                                            if btn.is_displayed():
                                                btn.click()
                                                logger.info("Modal closed using OK button found in modal")
                                                time.sleep(2)
                                                closed = True
                                                break
                                    except:
                                        pass
                                
                                # Try clicking anywhere on modal to dismiss (some modals close on click)
                                if not closed:
                                    try:
                                        modal.click()
                                        logger.info("Modal clicked to dismiss")
                                        time.sleep(1)
                                    except:
                                        pass
                                
                                break
                    except:
                        continue
                
                # If no modal found by selectors, try XPath for any dialog/modal
                if not modal_found:
                    try:
                        # Look for any element containing "active session" text
                        active_session_elements = driver.find_elements(By.XPATH, "//*[contains(translate(text(), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'active session') or contains(translate(text(), 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz'), 'already active')]")
                        if active_session_elements:
                            logger.info("Found 'active session' text, looking for close button...")
                            # Find parent dialog/modal
                            for elem in active_session_elements:
                                try:
                                    # Find the dialog container
                                    dialog = elem.find_element(By.XPATH, "./ancestor::div[contains(@class, 'dialog') or contains(@class, 'modal') or @role='dialog']")
                                    # Try to find close button in dialog
                                    close_btns = dialog.find_elements(By.XPATH, ".//button | .//a | .//input[@type='button' or @type='submit']")
                                    for btn in close_btns:
                                        btn_text = btn.text.lower() if btn.text else ''
                                        if 'ok' in btn_text or 'close' in btn_text or btn.get_attribute('value') in ['OK', 'Ok']:
                                            if btn.is_displayed():
                                                btn.click()
                                                logger.info("Active session modal closed")
                                                time.sleep(2)
                                                break
                                except:
                                    continue
                    except:
                        pass
                
                # Also check for JavaScript alert dialogs
                try:
                    alert = driver.switch_to.alert
                    alert_text = alert.text.lower()
                    if 'active session' in alert_text:
                        logger.info("Found 'active session' alert, accepting...")
                    alert.accept()
                    logger.info("Alert dialog accepted")
                    time.sleep(1)
                except:
                    pass
                    
            except Exception as e:
                logger.warning(f"Error closing modal: {str(e)}")
        
        # Check for modals after login (before OTP)
        time.sleep(2)
        close_modal_if_present()
        
        # Check again after OTP entry (if OTP was entered)
        time.sleep(2)
        close_modal_if_present()
        
        # Check one more time after final login
        time.sleep(3)
        close_modal_if_present()
        
        # Open the first savings account from the "My Accounts" list. This
        # navigates to the account details page which contains the account
        # selector dropdown used to switch between accounts.
        account_element = None
        try:
            account_element = wait.until(
                EC.presence_of_element_located((By.XPATH, '//span[contains(text(), "8014929911")]/ancestor::li[contains(@class, "savings")]'))
            )
            try:
                wait.until(EC.element_to_be_clickable(account_element))
                account_element.click()
            except:
                driver.execute_script("arguments[0].click();", account_element)
        except:
            try:
                account_element = wait.until(
                    EC.presence_of_element_located((By.XPATH, '//li[contains(@class, "savings")]//span[text()=" 8014929911"]/ancestor::li'))
                )
                try:
                    wait.until(EC.element_to_be_clickable(account_element))
                    account_element.click()
                except:
                    driver.execute_script("arguments[0].click();", account_element)
            except Exception as e:
                # Log where we ended up so login rejections are visible in the logs
                try:
                    dialogs = [' '.join(m.text.split())[:300] for m in driver.find_elements(By.CSS_SELECTOR, 'div[role="dialog"]') if m.is_displayed()]
                    logger.error(f"Account not found. URL: {driver.current_url} | Title: {driver.title} | Open dialogs: {dialogs}")
                except Exception:
                    pass
                raise Exception(f"Could not find or click account: {str(e)}")

        time.sleep(5)  # Wait for the account details page + transaction table to load

        # Discover every (non-card) account number from the selector dropdown.
        # Masked debit/credit cards are ignored automatically.
        account_numbers = get_account_numbers_from_dropdown(driver)
        if not account_numbers:
            # Fallback to the known primary account if the dropdown can't be read
            account_numbers = ['8014929911']
            logger.warning("Dropdown could not be read; falling back to primary account")
        logger.info("Accounts to scrape: %d", len(account_numbers))

        # Iterate over each account, switching via the dropdown, and collect data.
        accounts_data = []
        for index, acc_number in enumerate(account_numbers):
            if index == 0:
                # First account is already open (clicked from "My Accounts").
                time.sleep(2)  # ensure its panel is fully rendered
            else:
                if not select_account_in_dropdown(driver, wait, acc_number):
                    logger.warning("Could not select account %d", index + 1)
                    continue

            available_balance, current_balance, total_holds = extract_panel_balances(driver)
            transactions = extract_transactions(driver)

            accounts_data.append({
                'account_number': acc_number,
                'available_balance': available_balance,
                'current_balance': current_balance,
                'total_holds': total_holds,
                'transactions': transactions,
                'transaction_count': len(transactions)
            })
            logger.info("Scraped account %d: %d transactions", index + 1, len(transactions))

        # Use the first account for the backward-compatible top-level fields.
        first = accounts_data[0] if accounts_data else {}
        return {
            'success': True,
            'accounts': accounts_data,
            'account_count': len(accounts_data),
            # Backward-compatible fields (first account)
            'balance': first.get('available_balance', 'Not found'),
            'current_balance': first.get('current_balance', 'Not found'),
            'total_holds': first.get('total_holds', 'Not found'),
            'account_number': first.get('account_number'),
            'transactions': first.get('transactions', []),
            'transaction_count': first.get('transaction_count', 0)
        }
        
    except Exception as e:
        error_msg = str(e)
        error_type = type(e).__name__
        
        if isinstance(e, BankLoginPageUnavailable):
            return {"success": False, "error_type": error_type, "error": error_msg}

        # Check if it's a session error and we can retry
        if 'InvalidSessionIdException' in error_type or 'invalid session' in error_msg.lower():
            logger.warning(f"Browser session invalid: {error_msg}")
            if retry_count < max_retries:
                try:
                    if driver:
                        driver.quit()
                except:
                    pass
                time.sleep(3)
                logger.info(f"Retrying scrape due to session error (attempt {retry_count + 1}/{max_retries})...")
                return scrape_account_data(username, password, headless, retry_count + 1)
        
        # Log full exception details
        logger.error(f"Scraping failed: {error_type}: {error_msg}", exc_info=True)
        
        # Get more details for Selenium exceptions
        if hasattr(e, 'msg'):
            error_msg = f"{error_type}: {e.msg}"
        elif hasattr(e, 'message'):
            error_msg = f"{error_type}: {e.message}"
        else:
            error_msg = f"{error_type}: {str(e)}"
        
        return {
            'success': False,
            'error': error_msg,
            'error_type': error_type,
            'balance': None,
            'current_balance': None,
            'total_holds': None,
            'transactions': []
        }
    finally:
        if driver:
            # Always quit, even if the tab crashed: quit() stops chromedriver and
            # kills the Chrome process, otherwise they leak and eat memory
            try:
                driver.quit()
            except:
                pass

@app.get("/")
def read_root():
    return {"message": "ComBank Digital Scraper API", "version": "1.0.0"}


@app.get("/auth/status")
def auth_status():
    """Check OAuth token status"""
    try:
        credentials = load_tokens()
        if not credentials:
            return {
                "authenticated": False,
                "message": "No tokens found. Please set tokens using POST /auth/tokens or seed MongoDB using seed_tokens.py"
            }
        
        # Check if token is valid
        if credentials.expired:
            if credentials.refresh_token:
                try:
                    credentials.refresh(GoogleRequest())
                    save_tokens(credentials)  # Save refreshed tokens to MongoDB
                    return {
                        "authenticated": True,
                        "message": "Tokens refreshed successfully and saved to MongoDB",
                        "expired": False
                    }
                except Exception as e:
                    return {
                        "authenticated": False,
                        "message": f"Token expired and refresh failed: {str(e)}. Please update tokens using POST /auth/tokens"
                    }
            else:
                return {
                    "authenticated": False,
                    "message": "Token expired and no refresh token available. Please set tokens using POST /auth/tokens"
                }
        
        return {
            "authenticated": True,
            "message": "Tokens are valid",
            "expired": False,
            "scopes": credentials.scopes
        }
    except Exception as e:
        return {
            "authenticated": False,
            "message": f"Error checking status: {str(e)}"
        }


class TokenRequest(BaseModel):
    access_token: str
    refresh_token: str

@app.get("/auth/tokens")
def get_tokens():
    """Get current access token and refresh token (for VPS deployment)"""
    try:
        credentials = load_tokens()
        if not credentials:
            raise HTTPException(
                status_code=404,
                detail="No tokens found. Please authenticate first at /auth/google"
            )
        
        # Refresh token if expired
        if credentials.expired and credentials.refresh_token:
            try:
                credentials.refresh(GoogleRequest())
                save_tokens(credentials)
            except Exception as e:
                logger.warning(f"Could not refresh token: {str(e)}")
        
        return {
            "success": True,
            "access_token": credentials.token,
            "refresh_token": credentials.refresh_token,
            "expired": credentials.expired,
            "token_uri": credentials.token_uri,
            "scopes": credentials.scopes,
            "instructions": {
                "for_vps": "Copy these tokens and set them as environment variables:",
                "access_token_env": "GOOGLE_ACCESS_TOKEN",
                "refresh_token_env": "GOOGLE_REFRESH_TOKEN",
                "note": "The refresh token is long-lived and can be used to get new access tokens automatically."
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting tokens: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Error retrieving tokens: {str(e)}")

@app.post("/auth/tokens")
def set_tokens(request: TokenRequest):
    """Manually set access token and refresh token (for VPS deployment)"""
    try:
        if not request.access_token or not request.refresh_token:
            raise HTTPException(
                status_code=400,
                detail="Both access_token and refresh_token are required"
            )
        
        # Create credentials object
        credentials = Credentials(
            token=request.access_token,
            refresh_token=request.refresh_token,
            token_uri="https://oauth2.googleapis.com/token",
            client_id=GOOGLE_CLIENT_ID,
            client_secret=GOOGLE_CLIENT_SECRET,
            scopes=SCOPES
        )
        
        # Verify token works by trying to refresh if expired
        if credentials.expired:
            try:
                credentials.refresh(GoogleRequest())
            except Exception as e:
                raise HTTPException(
                    status_code=400,
                    detail=f"Invalid refresh token: {str(e)}"
                )
        
        # Save tokens
        save_tokens(credentials)
        
        logger.info("Tokens set manually via API")
        
        return {
            "success": True,
            "message": "Tokens saved successfully",
            "expired": credentials.expired,
            "note": "Tokens are now stored and will be used for Gmail API access"
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error setting tokens: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Error setting tokens: {str(e)}")

@app.get("/auth/tokens/export")
def export_tokens():
    """Export tokens as JSON (for backup/VPS deployment)"""
    try:
        credentials = load_tokens()
        if not credentials:
            raise HTTPException(
                status_code=404,
                detail="No tokens found. Please authenticate first at /auth/google"
            )
        
        # Refresh token if expired
        if credentials.expired and credentials.refresh_token:
            try:
                credentials.refresh(GoogleRequest())
                save_tokens(credentials)
            except Exception as e:
                logger.warning(f"Could not refresh token: {str(e)}")
        
        token_data = {
            "access_token": credentials.token,
            "refresh_token": credentials.refresh_token,
            "token_uri": credentials.token_uri,
            "client_id": credentials.client_id,
            "client_secret": credentials.client_secret,
            "scopes": credentials.scopes,
            "expired": credentials.expired
        }
        
        return {
            "success": True,
            "tokens": token_data,
            "instructions": {
                "for_vps": "Use these tokens in your VPS deployment:",
                "method1": "Set environment variables: GOOGLE_ACCESS_TOKEN and GOOGLE_REFRESH_TOKEN",
                "method2": "Or use POST /auth/tokens endpoint to set them programmatically",
                "method3": "Or copy google_tokens.json file to your VPS"
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error exporting tokens: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Error exporting tokens: {str(e)}")

@app.post("/scrape")
def scrape_endpoint(request: LoginRequest):
    """Scrape account data using provided credentials"""
    logger.info("Received scrape request (headless=%s)", request.headless)
    try:
        result = scrape_account_data(request.username, request.password, headless=request.headless)
        
        if not result['success']:
            error_detail = result.get('error', 'Unknown error')
            error_type = result.get('error_type', 'Exception')
            logger.error(f"Scraping failed: {error_type}: {error_detail}")
            raise HTTPException(
                status_code=502 if error_type == "BankLoginPageUnavailable" else 500,
                detail={
                    "error": error_detail,
                    "error_type": error_type,
                    "message": "Scraping failed. Check logs for details."
                }
            )
        
        logger.info("Scraping completed successfully")
        return result
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Exception in scrape_endpoint: {str(e)}", exc_info=True)
        raise HTTPException(
            status_code=500, 
            detail={
                "error": str(e),
                "error_type": type(e).__name__,
                "message": "An unexpected error occurred. Check server logs for details."
            }
        )
