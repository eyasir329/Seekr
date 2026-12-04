"""What the box may fetch: public http(s) addresses only (standard library).

The box fetches URLs that come from search results, from pages and from you. Without this check a URL like
http://169.254.169.254/ (the cloud metadata service) or http://127.0.0.1:8181/ (the model server) could be read
through the API. Every hop of a redirect is checked again (fetch.py follows redirects one at a time)."""
import ipaddress
import socket
from urllib.parse import urlsplit

BLOCKED_HOSTS = {"localhost", "metadata.google.internal", "metadata", "kubernetes.default"}


class UnsafeURL(ValueError):
    pass


def _bad_ip(ip):
    ip = ipaddress.ip_address(ip)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:      # ::ffff:127.0.0.1
        ip = ip.ipv4_mapped
    return (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast
            or ip.is_unspecified or (isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.ip_network("100.64.0.0/10")))


def check_url(url, resolve=True):
    """-> the URL if it is a public http(s) address, else UnsafeURL. resolve=False skips DNS (tests, offline)."""
    if not isinstance(url, str) or len(url) > 4096:
        raise UnsafeURL("not a URL")
    p = urlsplit(url.strip())
    if p.scheme not in ("http", "https"):
        raise UnsafeURL(f"only http and https are fetched, not {p.scheme or 'no scheme'!r}")
    host = (p.hostname or "").rstrip(".").lower()
    if not host:
        raise UnsafeURL("no host in the URL")
    if host in BLOCKED_HOSTS or host.endswith((".internal", ".local", ".localhost")):
        raise UnsafeURL(f"{host} is not a public host")
    try:
        if _bad_ip(host):
            raise UnsafeURL(f"{host} is not a public address")
        return url.strip()
    except ValueError as e:
        if isinstance(e, UnsafeURL):
            raise
    if resolve:
        try:
            infos = socket.getaddrinfo(host, p.port or (443 if p.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
        except (socket.gaierror, UnicodeError) as e:
            raise UnsafeURL(f"{host} does not resolve ({e})")
        for info in infos:
            if _bad_ip(info[4][0].split("%")[0]):
                raise UnsafeURL(f"{host} resolves to a non-public address")
    return url.strip()


def is_safe(url, resolve=True):
    try:
        check_url(url, resolve)
        return True
    except UnsafeURL:
        return False
