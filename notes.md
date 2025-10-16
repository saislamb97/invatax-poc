# Ops Note: Celery & Elasticsearch

## Celery & Monitoring

```bash
# Run commands:
celery -A invatex worker --loglevel=info
celery -A invatex beat --scheduler django --loglevel=info
celery -A invatex flower --port=5555 --address=0.0.0.0

```

## Elasticsearch Index Management

```bash
python3.12 manage.py search_index --create   # create indices
python3.12 manage.py search_index --populate # index existing rows
# or in one go:
python3.12 manage.py search_index --rebuild  # (delete+create+populate)

```

## System service

```bash
sudo systemctl daemon-reload
sudo systemctl restart invatex.service
sudo journalctl -u invatex.service -f

chmod +x runner.sh
```
