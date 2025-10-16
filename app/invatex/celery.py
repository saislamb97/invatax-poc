# invatex/celery.py
from __future__ import annotations
import os
from celery import Celery

# Set default Django settings module
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'invatex.settings')

# Initialize Celery app
app = Celery('invatex')

# Use RabbitMQ broker with guest login (no password)
app.conf.broker_url = 'amqp://guest@localhost:5672/'

# Ensure Celery retries connecting to the broker on startup
app.conf.broker_connection_retry_on_startup = True

# Load other settings from Django settings with CELERY_ prefix
app.config_from_object('django.conf:settings', namespace='CELERY')

# Discover tasks from all registered Django app configs
app.autodiscover_tasks()

# Run commands: 
# celery -A invatex worker --loglevel=info
# celery -A invatex beat --scheduler django --loglevel=info
# celery -A invatex flower --port=5555 --address=0.0.0.0 --loglevel=info
