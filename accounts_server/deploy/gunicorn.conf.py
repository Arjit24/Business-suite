"""gunicorn settings for the accounts server: no access log, nothing personal in the error log.

One worker process with threads, so the in-memory rate limits (accounts.ratelimit) count every
request once instead of once per worker.
"""

bind = "0.0.0.0:8000"
workers = 1
worker_class = "gthread"
threads = 8
timeout = 30
graceful_timeout = 20
keepalive = 5
# Only Caddy reaches this port (it is not published), so its X-Forwarded-Proto is trusted.
forwarded_allow_ips = "*"
# Requests are small JSON; refuse anything else early.
limit_request_line = 4096
limit_request_fields = 50

accesslog = None  # never: an access log would name every visitor
disable_redirect_access_to_syslog = True
# No control socket (gunicorn 27+): nothing uses it, and its default path is a home folder
# the container can't write to, which logs an error at every start.
control_socket_disable = True
loglevel = "warning"  # gunicorn's debug lines include the client's address
# gunicorn's own error log goes through the same formatter as Django's (accounts.log), which
# blanks anything that looks like an IP address.
logconfig_dict = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {"private": {"()": "accounts.log.PrivateFormatter"}},
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "private",
            "stream": "ext://sys.stderr",
        }
    },
    "loggers": {
        "gunicorn.error": {"handlers": ["console"], "level": "WARNING", "propagate": False},
        "gunicorn.access": {"handlers": [], "level": "CRITICAL", "propagate": False},
    },
}
