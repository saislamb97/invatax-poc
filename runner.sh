#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

# --- Python venv setup ---
if [ ! -d "venv" ]; then
  echo "📦 Creating virtual environment..."
  python3 -m venv venv
  source venv/bin/activate
  echo "📥 Installing requirements..."
  pip install --upgrade pip
  pip install -r requirements.txt || true
else
  echo "📂 Activating existing virtual environment..."
  source venv/bin/activate
  echo "🔄 Updating requirements..."
  pip install --upgrade pip
  pip install -r requirements.txt --upgrade || true
fi

# --- Refresh requirements.txt ---
# echo "📝 Exporting latest requirements.txt..."
# pip freeze > requirements.txt

# Kill old processes on common ports
for port in 8000 5555; do
  pid=$(lsof -ti:$port || true)
  [[ -n "$pid" ]] && kill -9 "$pid" || true
done

# --- Redis ---
if nc -z 127.0.0.1 6379; then
  echo "🧹 Flushing Redis cache..."
  redis-cli FLUSHALL || true
else
  echo "⚠️ Redis not running, skipping."
fi

# --- RabbitMQ ---
if nc -z 127.0.0.1 5672; then
  echo "✅ RabbitMQ is running."
else
  echo "⚠️ RabbitMQ not running, skipping."
fi

# --- Elasticsearch ---
if nc -z 127.0.0.1 9200; then
  echo "✅ Elasticsearch is running."
else
  echo "❌ Elasticsearch not running on :9200"; exit 1
fi

# --- Kafka ---
if nc -z 127.0.0.1 9092; then
  echo "✅ Kafka is running."
else
  echo "❌ Kafka not running on :9092"; exit 1
fi

# --- Database check ---
echo "⏳ Waiting for Postgres on port 5432..."
until nc -z 127.0.0.1 5432; do
  sleep 2
done
echo "✅ Postgres is ready."

# --- Frontend build (chatbot) ---
if [ -d "chatbot" ]; then
  echo "🌐 Building frontend (chatbot)..."
  cd chatbot
  npm install
  npm run build
  cd ..
else
  echo "⚠️ chatbot directory not found, skipping frontend build."
fi

# --- Django setup ---
echo "📦 Running Django setup..."
cd app
python manage.py makemigrations --noinput
python manage.py migrate --noinput || { echo "❌ Migration failed"; exit 1; }
python manage.py collectstatic --noinput

# --- Bootstrap defaults ---
echo "🗝️ Seeding defaults..."
python manage.py seed_default_superuser || true
python manage.py seed_default_billing || true
python manage.py fix_agent_appearance || true
python manage.py seed_default_voice || true
python manage.py seed_default_llm_config || true
python manage.py seed_default_retrieve_config || true
cd ..

echo "🚀 Starting services..."
honcho start &
HONCHO_PID=$!

# Wait for Django port to be ready
echo "⏳ Waiting for Django on port 8000..."
until nc -z 127.0.0.1 8000; do
  sleep 2
done
echo "✅ Django is ready."

# Rebuild search index
cd app
echo "🔍 Rebuilding search index..."
python manage.py search_index --rebuild -f || {
  echo "❌ search_index failed"; kill -9 $HONCHO_PID; exit 1;
}
cd ..

wait $HONCHO_PID
