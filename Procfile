web: cd app && python3.12 manage.py runserver 0.0.0.0:8002
worker: cd app && celery -A invatex worker -l info
beat: cd app && celery -A invatex beat -l info
flower: cd app && celery -A invatex flower --address=0.0.0.0 --port=5556