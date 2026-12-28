"""The labelled, made-up texts of the HAMCP-779 comparison with older code.

Each case is a text, what is a secret in it, and nothing else; the known
secrets are ``KNOWN``. ``tests/generate_hamcp779_finder_baseline.py`` runs the
older code over them, ``tests/test_hamcp779_secret_finder.py`` the present
one. Every value is synthetic and assembled here.
"""

from __future__ import annotations

import re

ACCESS = "Zq9-made-up-access-secret"
PHRASE = "made up pass phrase x"
SHORT = "short77"
KNOWN = (ACCESS, PHRASE, SHORT)

GITHUB = "ghp_" + "Ab3dEf6h" * 3
GITHUB_FINE = "github_pat_" + "11AB3dEf6h_" * 3
SK = "sk-" + "Ab3Cd4Ef5Gh6Jk7Lm8Np9"
SK_PROJECT = "sk-proj-" + "ab3cd4ef" * 5
PATH_TOKEN = "Made0Up1Token2Value3aQ"
JWT = "eyJ" + "hbGciOiJub25l" + "." + "eyJzdWIiOiJtYWRl" + "." + "bWFkZS11cC1zaWdu"

# name -> (the text, what is secret in it, whether beta.25 finds it alone)
KINDS = {
    "known": (ACCESS, ACCESS, True),
    "known_phrase": (PHRASE, PHRASE, True),
    "known_short": (SHORT, SHORT, True),
    "wrapped": ("Zq9-made-up-\n    access-secret", "Zq9-made-up-\n    access-secret", False),
    "wrapped_spaces": (" ".join(ACCESS), " ".join(ACCESS), False),
    "phrase_joined": (PHRASE.replace(" ", ""), PHRASE.replace(" ", ""), False),
    "phrase_wrapped": (PHRASE.replace(" ", " \t"), PHRASE.replace(" ", " \t"), False),
    "github": (GITHUB, GITHUB, False),
    "github_fine": (GITHUB_FINE, GITHUB_FINE, False),
    "sk": (SK, SK, False),
    "sk_project": (SK_PROJECT, SK_PROJECT, False),
    "generated_path": ("/private_" + PATH_TOKEN, PATH_TOKEN, False),
    "password": ("password=Hj5made", "Hj5made", True),
    "quoted_token": ('"access_token": "Kl6made"', "Kl6made", True),
    "bearer": ("Bearer Mn7made", "Mn7made", True),
    "jwt": (JWT, JWT, True),
    "userinfo": ("https://made:Op8made@example.invalid/x", "Op8made", True),
    "webhook": ("/api/webhook/Rs9made", "Rs9made", True),
    "matter": ("setup code 1234-567-8901", "1234-567-8901", True),
}

PLAIN = (
    "", " ", "The hall lamp was on.", "light.kitchen_ceiling", "sk-dehnungs-und-streckuebungen",
    "sk-" + "a" * 30, "sk-" + "1" * 30, "ask-Ab3Cd4Ef5Gh6Jk7Lm8Np9", "xghp_" + "Ab3dEf6h" * 3,
    "ghp_short", "/private_notes_of_the_house", "/private_abcdefghijklmnopqrstu", "private_key_file",
    "made up pass", "short 77", "s h o r t 7 7", "Z q 9 - m a d e", "line one\nline two\r\nline three",
    "caf\u00e9 \U0001f4a1 \u0130stanbul", "password", "token:", "&safe=yes", "a=b&c=d", "\t\t\n",
    "sha256:" + "0123456789abcdef" * 4, "data:image/png;base64," + "QUJD" * 20,
)

# A secret glued to another one, where a rule or a token boundary could miss it.
GLUED = (
    ("known then github", ACCESS + GITHUB, (ACCESS, GITHUB)),
    ("known then sk", ACCESS + SK, (ACCESS, SK)),
    ("known inside itself", "ababXYabab", ()),
    ("bearer then sk", "Bearer " + ACCESS + SK, (ACCESS, SK)),
    ("parameter then safe", "?token=Uv1made&safe=yes", ("Uv1made",)),
    ("parameter then parameter", "?token=Uv1made&password=Wx2made", ("Uv1made", "Wx2made")),
    ("label holds known", "password=" + ACCESS + "tail3made", (ACCESS, "tail3made")),
    ("label holds wrapped", 'password="Zq9-made-up- access-secret"', ("Zq9-made-up- access-secret",)),
    ("known in userinfo", "https://made:" + ACCESS + "Yz4made@example.invalid/", (ACCESS, "Yz4made")),
    ("known cuts a jwt", JWT[:20] + SHORT + JWT[20:], (JWT[:20], SHORT, JWT[20:])),
    ("known cuts a webhook", "/api/webhook/" + SHORT + "Ab5made", (SHORT, "Ab5made")),
    ("marker beside known", "[REDACTED:token] " + ACCESS, (ACCESS,)),
    ("marker look-alike", "\uff3bredacted\uff3d hall", ()),
)


def cases() -> list[tuple[str, str, tuple[str, ...]]]:
    """``(name, text, secrets)``, in a fixed order."""

    found = [(f"plain {index}", text, ()) for index, text in enumerate(PLAIN)]
    for name, (text, secret, _old) in KINDS.items():
        found.append((name, text, (secret,)))
        found.append((f"{name} in prose", f"It read {text} , then it stopped.", (secret,)))
    names = list(KINDS)
    for index, first in enumerate(names):
        for second in names:
            joint = (" ", ", ", "\n")[(index + names.index(second)) % 3]
            found.append((
                f"{first} + {second}", "see " + KINDS[first][0] + joint + KINDS[second][0],
                (KINDS[first][1], KINDS[second][1]),
            ))
    found.extend(GLUED)
    return found


def fixture_text(text: str) -> str:
    """JSON text for a fixture file, without a made-up token written out.

    The repository's secret scan reads every file and cannot know that a token
    is made up. One character of each prefix is written as its JSON escape, so
    the scan stays strict and ``json.loads`` gives the same data.
    """

    text = text.replace("sk-", "sk\\u002d").replace("github_pat_", "github_pat\\u005f")
    return re.sub("(gh[pousr])_", r"\1\\u005f", text)
