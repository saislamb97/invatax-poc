web: cd app && python manage.py runserver 0.0.0.0:8000
worker: cd app && celery -A teamai worker --loglevel=info
beat: cd app && celery -A teamai beat --scheduler django --loglevel=info
flower: cd app && celery -A teamai flower --port=5555 --address=0.0.0.0
kafka: cd app && bash -c "python manage.py kafka_consume || (echo '❌ Kafka consumer failed' && kill 0)"
