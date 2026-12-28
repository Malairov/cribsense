"""Azure Functions Python v2 entry point for a future deployment."""

import azure.functions as func

from api.main import app as fastapi_app

app = func.AsgiFunctionApp(app=fastapi_app, http_auth_level=func.AuthLevel.ANONYMOUS)
