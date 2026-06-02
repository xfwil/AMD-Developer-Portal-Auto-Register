# AMD Creator

Bulk auto-registration for AMD Developer Portal with Digital Ocean cloud credit submission.

## Features

- **Multi-step registration**: Sign-up → Email verification → Account activation → OKTA login → Credit request
- **Anti-detection**: Uses Camoufox (Firefox anti-detect browser)
- **Smart retry**: Akamai challenge handling with automatic resubmit
- **OKTA API login**: PKCE flow with email OTP fallback
- **Digital Ocean credit**: Auto-submit Marketo credit form
- **Concurrent processing**: Semaphore-based parallel execution

## Prerequisites

```bash
pip install -r requirements.txt
```

## Usage

```bash
python amd_register.py accounts.txt [options]
```

### Options

- `--workers N` - Max concurrent browsers (default: 2)
- `--amd-password PASS` - AMD account password (default: `Lolipop1902@`)
- `--location LOCATION` - Country/location (default: Indonesia)
- `--no-headless` - Run with visible browser UI
- `--output FILE` - Success output file (default: success.txt)
- `--failed FILE` - Failed output file (default: failed.txt)

### Example

```bash
# Register 5 accounts concurrently
python amd_register.py accounts.txt --workers 5

# Visible browser for debugging
python amd_register.py accounts.txt --no-headless --workers 1

# Custom passwords and output files
python amd_register.py accounts.txt --amd-password "MyPass123!" --output result.txt --failed errors.txt
```

## Accounts File Format

Create `accounts.txt` with one account per line:

```
email:gmail_password
email:gmail_password:company
```

### Example

```
user1@example.com:GmailPass123
user2@example.com:GmailPass456:Tech Corp
```

- **email**: Email address used for AMD registration
- **gmail_password**: Password for Gmail login (to fetch verification tokens)
- **company**: Optional company name (defaults to "None")

Names are auto-generated using the Faker library.

## Output

### Success (`success.txt`)

```
email:amd_password:bearer_token
```

### Failed (`failed.txt`)

```
email|error_reason
```

## Flow

1. **Sign-up** - Fill AMD registration form via browser
2. **Email verification** - Login to Gmail, extract access token
3. **Activation** - Submit token + password to activate account
4. **OKTA login** - Authenticate via API (PKCE flow)
5. **Credit request** - Submit Digital Ocean credit form via Marketo API

## Notes

- Gmail must have 2FA disabled for auto-login to work
- Akamai challenges are handled automatically (30s timeout, then resubmit)
- If OKTA requires email OTP, script fetches 6-digit code from Gmail
- Marketo form uses API if available, falls back to direct DOM manipulation

## License

MIT
