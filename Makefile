# You can set these variables from the command line.
PORT =
ENV ?= production
APP_NAME = wbozon

MANAGE := python $(shell pwd)/manage.py

export PYTHONPATH := $(shell pwd)/djangoapp:$(PYTHONPATH)

serve:
	gunicorn $(APP_NAME).wsgi:application --bind 0.0.0.0:$(PORT) --limit-request-line=8190 --chdir=djangoapp

release: migrate

migrate:
	$(MANAGE) migrate --noinput --settings=$(APP_NAME).settings.$(ENV)
