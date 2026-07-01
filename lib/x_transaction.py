"""
Runtime generation of X's ``x-client-transaction-id`` request header.

X binds each API request to a per-(method, path) transaction id derived from key
material published on the logged-out ``x.com/home`` page (a ``twitter-site-verification``
meta value and animated ``loading-x-anim`` SVGs) plus its ``ondemand.s`` script. A
captured id keeps working until X rotates that material; generating it at request time
means a rotation self-heals instead of returning ``403``.

This wraps the ``XClientTransaction`` package (``x_client_transaction``). Everything is
best-effort: if the package is missing, or the guest-session bootstrap fails, the
signer yields ``None`` and the caller falls back to any statically captured header.
"""

X_HOME_URL = "https://x.com/home"

# (connect, read) timeouts for the guest bootstrap. These are fast CDN-served
# resources; keep the ceiling low so a hang can't stall a feed request for long
# before falling back to the captured static header.
_BOOTSTRAP_TIMEOUT = (5, 10)


class XTransactionSigner:
    """Builds transaction ids from the public home-page key material.

    The underlying ``ClientTransaction`` is bootstrapped lazily from an unauthenticated
    (guest) session and cached; the key material needs no login cookies. Call
    :meth:`reset` after a ``403`` so the next id rebuilds from freshly-fetched material.
    """

    def __init__(self):
        self._client = None
        self._attempted = False

    def transaction_id(self, method, path):
        """Return a transaction id for ``method``/``path``, or ``None`` if unavailable."""
        client = self._ensure_client()
        if client is None:
            return None
        try:
            return client.generate_transaction_id(method=method, path=path)
        except Exception as e:
            print(f"WARNING: failed to generate x-client-transaction-id, falling "
                  f"back to captured header if present: {e}")
            return None

    def is_operational(self):
        """True once a client has been built (i.e. dynamic generation is working)."""
        return self._client is not None

    def reset(self):
        """Discard the cached client so the next call rebuilds from fresh key material."""
        self._client = None
        self._attempted = False

    def _ensure_client(self):
        if not self._attempted:
            self._attempted = True
            self._client = self._build_client()
        return self._client

    @staticmethod
    def _build_client():
        try:
            import bs4
            import requests
            from x_client_transaction import ClientTransaction
            from x_client_transaction.utils import generate_headers, get_ondemand_file_url
        except ImportError:
            print("WARNING: XClientTransaction not installed; using captured "
                  "x-client-transaction-id if present. Install it (see requirements.txt) "
                  "for self-healing transaction ids.")
            return None
        try:
            session = requests.Session()
            session.headers.update(generate_headers())
            home_page = bs4.BeautifulSoup(
                session.get(X_HOME_URL, timeout=_BOOTSTRAP_TIMEOUT).content, "html.parser")
            ondemand_file = session.get(
                get_ondemand_file_url(home_page), timeout=_BOOTSTRAP_TIMEOUT).text
            return ClientTransaction(home_page_response=home_page,
                                     ondemand_file_response=ondemand_file)
        except Exception as e:
            print(f"WARNING: could not bootstrap X transaction signer from x.com "
                  f"(using captured x-client-transaction-id if present): {e}")
            return None
