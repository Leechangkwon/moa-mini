"""Strict-CSP local web application and HTML view layer for MOA-Mini."""

from apps.web.server import MoaWebApp, WebResponse, run_server

__all__ = ["MoaWebApp", "WebResponse", "run_server"]
