"""HTTP transport layer (routing, request handler, static files, terminal proxy).

Named ``httpd`` rather than ``http``: server.py is launched as a script, which puts
this package's parent directory first on sys.path, and a ``bridge/http`` package
would shadow the standard library ``http`` module.
"""
