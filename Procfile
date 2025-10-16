web: cd app && python3.12 manage.py runserver 0.0.0.0:8002
worker: cd app && celery -A invatex worker --loglevel=info --hostname=invatex-worker@%h --pidfile=/tmp/invatex-celery-worker.pid -Q default,memory
beat: cd app && celery -A invatex beat --scheduler django --loglevel=info --pidfile=/tmp/invatex-celery-beat.pid
flower: cd app && celery -A invatex flower --address=0.0.0.0 --port=5556

# (Optional) split queues into dedicated workers instead of one multi-queue worker:
# worker_default: cd app && celery -A invatex worker --loglevel=info --hostname=invatex-worker-default@%h --pidfile=/tmp/invatex-worker-default.pid -Q default
# worker_memory:  cd app && celery -A invatex worker --loglevel=info --hostname=invatex-worker-memory@%h --pidfile=/tmp/invatex-worker-memory.pid -Q memory
