"""Read-only connection test for TallyPrime's local XML server."""

import urllib.error
import urllib.request

URL = "http://localhost:9000"
# Read-only Collection export; does not create, alter, or delete data.
XML_BODY = """<ENVELOPE>
  <HEADER>
    <VERSION>1</VERSION>
    <TALLYREQUEST>Export</TALLYREQUEST>
    <TYPE>Collection</TYPE>
    <ID>List of Ledgers</ID>
  </HEADER>
  <BODY>
    <DESC>
      <STATICVARIABLES>
        <SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>
      </STATICVARIABLES>
    </DESC>
  </BODY>
</ENVELOPE>"""

req = urllib.request.Request(
    URL,
    data=XML_BODY.encode("utf-8"),
    headers={"Content-Type": "text/xml"},
    method="POST",
)
try:
    with urllib.request.urlopen(req, timeout=10) as resp:
        print(resp.read().decode("utf-8", errors="replace"))
except (urllib.error.URLError, TimeoutError, OSError):
    # Clean message when Tally is closed, unreachable, or no company is loaded.
    print("Connection to Tally failed or timed out. Tally may not be running or no company is loaded.")
