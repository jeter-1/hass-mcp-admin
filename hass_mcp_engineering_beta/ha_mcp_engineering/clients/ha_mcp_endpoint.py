"""Fixed ha-mcp endpoint texts and constants that outlive the client.

HAMCP-898 deleted the ha-mcp client; no code here opens a connection. The
dashboard analysis still accepts the operator texts, and the two contract
scripts still read the selector constants, until the ha-mcp options go.
"""


# HAMCP-351: exact 9.1.2 keeps the 9.1.0 strict /catalog/full admission.
# HAMCP-371: exact 9.2.0 keeps it too; http_transport.py, server.py and
# tool_catalog.py are byte-identical to 9.1.2 at 51e3aac7.
STRICT_FULL_SELECTOR_RELEASES = frozenset({"9.1.0", "9.1.2", "9.2.0"})
EXPECTED_SELECTOR_SUFFIX = "/catalog/full"

UPSTREAM_REDIRECT_REFUSED = "upstream_redirect_refused"
UPSTREAM_CATALOG_MODE_UNADMITTED = "upstream_catalog_mode_unadmitted"
UPSTREAM_CATALOG_SELECTOR_INVALID = "upstream_catalog_selector_invalid"

# Fixed operator remediation (design §3.3). No interpolation, ever.
UPSTREAM_REDIRECT_OPERATOR_MESSAGE = (
    "The ha-mcp endpoint answered with an HTTP redirect. Engineering does not "
    "follow redirects on ha-mcp connections. Set the upstream_dashboard_mcp_url "
    "option to the exact ha-mcp endpoint URL that answers without a redirect, "
    "then restart Engineering."
)
UPSTREAM_CATALOG_MODE_OPERATOR_MESSAGE = (
    "ha-mcp 9.1.0, 9.1.2 and 9.2.0 are admitted only through the full catalog endpoint. Set the "
    "upstream_dashboard_mcp_url option to the ha-mcp endpoint path ending in "
    "/catalog/full, then restart Engineering."
)
OPERATOR_MESSAGES = {
    UPSTREAM_REDIRECT_REFUSED: UPSTREAM_REDIRECT_OPERATOR_MESSAGE,
    UPSTREAM_CATALOG_MODE_UNADMITTED: UPSTREAM_CATALOG_MODE_OPERATOR_MESSAGE,
    UPSTREAM_CATALOG_SELECTOR_INVALID: UPSTREAM_CATALOG_MODE_OPERATOR_MESSAGE,
}
