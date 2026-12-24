"""Which files hold secrets."""
from __future__ import annotations

import re
from fnmatch import fnmatchcase

MASK = "[redacted:sensitive-file]"

_NAME = re.compile(
    r"(?i)\.env(?:rc|\.(?!(?:example|sample|template|dist|defaults?)$)[\w.${}-]+)?|.+\.env"  # .env.$STAGE too
    r"|\.dev\.vars(?:\.[\w-]+)?"
    r"|.+\.(?:pem|key|p12|pfx|jks|keystore|ppk|kdbx)"
    r"|id_|id_(?:rsa|dsa|ecdsa|ed25519)(?:[_.-](?!pub$)[\w.-]+)?"
    r"|\.?credentials?(?:[_-][\w-]+)*(?:\.(?:json|ya?ml|toml|ini|csv|txt|xml|cfg|conf|enc))?"
    r"|\.?secrets?(?:\.(?:dec|dev|enc|local|prod|production|sops|staging|test))?\.(?:json|ya?ml|toml|ini|txt)"
    r"|cookies?\.txt|cookie[_-]?jar(?:\.txt)?|[._]netrc|\.npmrc|\.pypirc|\.pgpass|\.htpasswd|\.git-credentials"
    r"|\.dockercfg|\.vault-token"
    r"|kubeconfig|service[_-]?account[\w.-]*\.json")
_ENCRYPTED = re.compile(r"\.(?:gpg|age|enc|asc)$")
_PATH = re.compile(
    r"/\.ssh/(?!(?:config|known_hosts|authorized_keys)|.*\.pub$)[^/]+$|/\.docker/config\.json$|/\.kube/config$")


def is_sensitive_path(path: str) -> bool:
    return bool(_NAME.fullmatch(file_name(path)) or _PATH.search("/" + path)
                or "/.e" in "/" + path and "*" in path and fnmatchcase(".env", path.rsplit("/", 1)[-1]))


def file_name(path: str) -> str:
    """The name of a file, .env for .env* too."""
    return _ENCRYPTED.sub("", path.rsplit("/", 1)[-1].rstrip("*?").removesuffix("."))
