"""Reviewed F3-B models and evidence-backed defensive limits."""

from __future__ import annotations

import re


RAW_EVIDENCE_MODEL = "f3-dashboard-raw-evidence-v1"
PATCH_MODEL = "f3-dashboard-json-pointer-patch-v1"
SEMANTIC_DIFF_MODEL = "f3-dashboard-semantic-diff-v1"
RISK_MODEL = "f3-dashboard-action-risk-v1"
PROPOSAL_MODEL = "f3-dashboard-update-proposal-v1"
ARTIFACT_SCHEMA = "f3-dashboard-write-artifact-v1"
VERIFICATION_MODEL = "f3-dashboard-exact-reread-v1"
ATOMICITY_MODEL = "f3-dashboard-atomicity-gate-v1"
OBSERVABILITY_MODEL = "f3-dashboard-observability-v1"

CANONICAL_URL_PATH = re.compile(r"^[a-z0-9_-]{1,256}$")
CANONICAL_OPERATION_ID = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
CANONICAL_PLAN_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{7,127}$")
UPSTREAM_CONFIG_HASH = re.compile(r"^[0-9a-f]{16}$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")

# HAMCP-641: the governed dashboard write is native.  Core's own
# ``lovelace/config/save`` is the only setter; the read evidence comes from the
# native raw read (HAMCP-640).  No ha-mcp release, MCP protocol or catalog
# identity is part of this path, and the ha-mcp tables that named them are gone.
PROTOCOL_VERSION = "direct-home-assistant-api-v1"
NATIVE_READ_CONTRACT_MODEL = "core_dashboard_native_read_v1"
NATIVE_SETTER_COMMAND = "lovelace/config/save"
# The exact Core websocket arguments of the one setter.  Anything else is
# refused before a send.
NATIVE_SETTER_ARGUMENTS = ("type", "url_path", "config")
# The plan-visible names of the native route, shared by planning, policy and
# the apply re-check so none of them hard-codes a provider or a tool.
NATIVE_DASHBOARD_PROVIDER = "core_dashboard"
NATIVE_DASHBOARD_ARGUMENT_MODEL = "exact_type_url_path_config_v1"
# Plans written before the native save named the ha-mcp provider and tool.
# They are refused by name at apply and never dispatched.
PRE_NATIVE_DASHBOARD_PROVIDER = "upstream_dashboard"
PRE_NATIVE_DASHBOARD_TOOL = "ha_config_set_dashboard"

# HAMCP-548: the current Engineering dashboard provider defaults to a
# 60,000-byte MCP response.  A configuration at 55,000 bytes reads back under
# it with about 1,300 bytes to spare over the largest read reply measured.
# Plan creation also refuses a result whose read-back would exceed the
# configured response limit (HAMCP-273), so a lower configured limit refuses
# by name before any write.
MAX_RAW_CONFIG_BYTES = 55_000
MAX_RESULT_CONFIG_BYTES = 55_000

# Existing bounded structured-provider evidence uses 16 KiB.  F3-B applies the
# same ceiling independently to patch growth, the canonical patch, and the
# complete reviewer diff instead of inventing an unbounded new payload class.
MAX_CONFIG_GROWTH_BYTES = 16_384
MAX_PATCH_BYTES = 16_384
MAX_SEMANTIC_DIFF_BYTES = 16_384
MAX_INDIVIDUAL_VALUE_BYTES = 8_192

# The authenticated approval surface contains every declared before/after
# operation value, not the complete dashboard.  This matches the existing
# reviewed per-operation configuration-projection ceiling and stays below the
# immutable dashboard artifact bound.
MAX_DASHBOARD_APPROVAL_PROJECTION_BYTES = 131_072

# The existing signed-registry reader accepts at most 256 KiB.  One immutable
# dashboard artifact must remain below that already-tested repository storage
# and CI handling envelope.
MAX_ARTIFACT_BYTES = 262_144

MIN_PATCH_OPERATIONS = 1
MAX_PATCH_OPERATIONS = 16
MAX_SEMANTIC_LEAF_CHANGES = 256
MAX_POINTER_CHARS = 1_024
MAX_POINTER_DEPTH = 32
MAX_JSON_DEPTH = 48
MAX_JSON_NODES = 10_000
MAX_DIFF_PREVIEW_CHARS = 192
MAX_DIFF_MISMATCH_PATHS = 32
# HAMCP-337: the complete-review bound applies to introduced or changed
# findings, the ones a reviewer must assess.  Unchanged findings elsewhere in
# the dashboard are context and have their own larger evidence bound, so an
# existing dashboard with many actions no longer refuses a small change.
# HAMCP-548: beside two 55,000-byte configurations, 256 findings leave room
# for a small change, but one plan that replaces a lot of content on such a
# dashboard can exceed the 256 KiB artifact bound.  That plan is refused by
# name before any write, and the same change goes through as two plans; how
# much fits depends on the kind of finding.
MAX_RISK_FINDINGS = 64
MAX_RISK_EVIDENCE_FINDINGS = 256
MAX_OBSERVABILITY_EVENTS = 128
MAX_EVENT_CODES = 16
MAX_TITLE_CHARS = 160
MAX_DESCRIPTION_CHARS = 2_000
MIN_EXPIRATION_MINUTES = 5
MAX_EXPIRATION_MINUTES = 1_440
ARTIFACT_RETENTION_DAYS = 30
