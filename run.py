#!/usr/bin/env python3
"""Display DNS records for a domain or URL and query crt.sh for certificate hostnames.

Usage: run the script and enter a domain or URL when prompted.
Requires: dnspython (pip3 install dnspython)
"""
import sys
from urllib.parse import urlparse
import urllib.request
import urllib.parse
import urllib.error
import time
import json
import webbrowser

try:
    import dns.resolver
    import dns.exception
except Exception:
    print("Missing dnspython. Install with: python3 -m pip install --user dnspython")
    sys.exit(1)

RESOLVER = dns.resolver.Resolver()
RESOLVER.lifetime = 5
RESOLVER.timeout = 3

# Common DNS types to query
RECORD_TYPES = [
    "A", "AAAA", "CNAME", "MX", "NS", "TXT", "SOA", "SRV",
    "NAPTR", "PTR", "CERT", "TLSA", "DS", "DNSKEY", "RRSIG", "SMIMEA", "SPF", "ANY"
]

def extract_domain(input_text: str) -> str:
    if not input_text:
        return ""
    text = input_text.strip()
    if "://" not in text:
        text = "http://" + text
    parsed = urlparse(text)
    return parsed.hostname or input_text

def query_record(domain: str, rtype: str):
    try:
        answers = RESOLVER.resolve(domain, rtype)
        return [a.to_text() for a in answers]
    except (dns.resolver.NoAnswer, dns.resolver.NXDOMAIN, dns.resolver.NoNameservers):
        return []
    except dns.exception.Timeout:
        return [f"<timeout querying {rtype}>"]
    except Exception as e:
        return [f"<error: {e}>"]

def print_records(domain: str, types=RECORD_TYPES):
    print(f"\nDNS records for: {domain}\n")
    for rtype in types:
        vals = query_record(domain, rtype)
        print(f"{rtype}:")
        if not vals:
            print("  (none)")
        else:
            for v in vals:
                print("  ", v)
    print()

USER_AGENT = "SubdomainTabber/1.1 (+https://github.com/zuijdam/SubdomainTabber)"


def _filter_names(names, domain: str):
    """Normalise hostnames and keep only those within the target domain."""
    found = set()
    for name in names:
        name = name.strip().lower().rstrip(".")
        if name.startswith("*."):
            name = name[2:]
        if name and (name == domain or name.endswith("." + domain)):
            found.add(name)
    return found


def _http_get_json(url: str, timeout: int):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read()
    if not data.strip():
        return []
    try:
        return json.loads(data.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        # crt.sh sometimes answers 200 with an HTML error page when overloaded
        raise ValueError("response was not JSON (service overloaded?)")


def query_crtsh(domain: str, timeout: int = 90, retries: int = 3):
    """Query crt.sh (certificate transparency). Returns (names, error_or_None).

    crt.sh is often slow or overloaded: wildcard queries regularly take
    30-60 seconds or fail with 502/503/429, so use a long timeout and retry
    with backoff instead of silently giving up.
    """
    q = urllib.parse.quote(f"%.{domain}")
    url = f"https://crt.sh/?q={q}&output=json"
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            parsed = _http_get_json(url, timeout)
            names = []
            for entry in parsed:
                names.extend(entry.get("name_value", "").splitlines())
                names.append(entry.get("common_name", "") or "")
            return _filter_names(names, domain), None
        except urllib.error.HTTPError as e:
            last_err = f"HTTP {e.code}"
        except Exception as e:  # timeout, connection reset, bad JSON, ...
            last_err = str(e) or e.__class__.__name__
        if attempt < retries:
            wait = 5 * attempt
            print(f"  crt.sh attempt {attempt}/{retries} failed ({last_err}); retrying in {wait}s...")
            time.sleep(wait)
    return set(), last_err


def query_certspotter(domain: str, timeout: int = 30, max_pages: int = 10):
    """Fallback: Cert Spotter public API (no key needed, rate-limited).

    Returns (names, error_or_None).
    """
    names = []
    after = None
    try:
        for _ in range(max_pages):
            params = {"domain": domain, "include_subdomains": "true", "expand": "dns_names"}
            if after:
                params["after"] = after
            url = "https://api.certspotter.com/v1/issuances?" + urllib.parse.urlencode(params)
            page = _http_get_json(url, timeout)
            if not page:
                break
            for entry in page:
                names.extend(entry.get("dns_names", []))
            after = page[-1].get("id")
            if not after:
                break
    except urllib.error.HTTPError as e:
        return _filter_names(names, domain), f"HTTP {e.code}"
    except Exception as e:
        return _filter_names(names, domain), str(e) or e.__class__.__name__
    return _filter_names(names, domain), None


def find_cert_names(domain: str):
    """Query crt.sh, and fall back to / supplement with Cert Spotter."""
    print("Querying crt.sh for certificate hostnames (passive, can take up to a minute)...")
    names, err = query_crtsh(domain)
    if err:
        print(f"  crt.sh failed: {err}")
    if err or not names:
        print("Querying Cert Spotter as fallback...")
        cs_names, cs_err = query_certspotter(domain)
        if cs_err:
            print(f"  Cert Spotter failed: {cs_err}")
        names |= cs_names
    return names


def open_host_tabs(names):
    """Open each discovered hostname directly (https://<hostname>) in new browser tabs."""
    for n in sorted(names):
        host = n.rstrip(".").rstrip("/")
        url = "https://" + host
        webbrowser.open_new_tab(url)

def main():
    try:
        user = input("Enter domain or URL: ").strip()
    except EOFError:
        return
    domain = extract_domain(user)
    if not domain:
        print("No domain parsed.")
        return
    print_records(domain)

    crt_names = find_cert_names(domain)
    if crt_names:
        print(f"\nCertificate transparency results ({len(crt_names)} unique names):")
        for n in sorted(crt_names):
            print(" ", n)

        # Ask user whether to open each discovered hostname directly in browser tabs
        open_q = input("\nOpen these hostnames (https://<host>) in new browser tabs? [y/N]: ").strip().lower()
        if open_q == "y":
            open_host_tabs(crt_names)
            print("Opened host pages in the default browser.")
        else:
            print("Skipped opening host pages.")
    else:
        print("\nNo certificate names found (see errors above, if any).")

if __name__ == "__main__":
    main()