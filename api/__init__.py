"""The Vinkoll HTTP API, mounted at /api/v1/ in vinkoll/urls.py.

A plain Python package, not a Django app: it owns no models and keeps every
inventory write inside cellar.services, so the web UI and the API share one
set of rules and one operation receipt log.
"""
