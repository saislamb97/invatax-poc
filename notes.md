# Ops Note: Celery & Elasticsearch

## Celery & Monitoring

```bash
# Run commands:
celery -A teamai worker --loglevel=info
celery -A teamai beat --scheduler django --loglevel=info
celery -A teamai flower --port=5555 --address=0.0.0.0

```

## Elasticsearch Index Management

```bash
python3 manage.py search_index --create   # create indices
python3 manage.py search_index --populate # index existing rows
# or in one go:
python3 manage.py search_index --rebuild  # (delete+create+populate)

# Kafka consumer
python manage.py kafka_consume

```

## System service

```bash
sudo systemctl daemon-reload
sudo systemctl restart teamai.service
sudo journalctl -u teamai.service -f

chmod +x runner.sh
```
