web: cd app && python3.12 manage.py runserver 0.0.0.0:8002
worker: cd app && celery -A invatex worker --loglevel=info
beat: cd app && celery -A invatex beat --scheduler django --loglevel=info
flower: cd app && celery -A invatex flower --port=5556 --address=0.0.0.0
