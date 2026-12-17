"""
WSGI config for the wbozon project.

It exposes the module-level ``application`` used by Django's development
server and by gunicorn in production.
"""

import os
import sys
from pathlib import Path

from django.core.wsgi import get_wsgi_application

# Project apps live next to this package in the djangoapp directory.
sys.path.append(str(Path(__file__).resolve(strict=True).parent.parent))
os.environ.setdefault(
    "DJANGO_SETTINGS_MODULE",
    "wbozon.settings.production",
)

application = get_wsgi_application()
