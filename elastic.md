# 🚀 Elasticsearch 9.x on WSL — Lightweight HTTP-only Setup

⚠️ **Note**: This setup **disables TLS and authentication**. It’s safe for **local development**, but **never use in production**.

---

## 1) Purge Existing Installation

Remove any previous Elasticsearch installation and data:

```bash
sudo systemctl stop elasticsearch
sudo apt-get purge -y elasticsearch
sudo rm -rf /etc/elasticsearch /var/lib/elasticsearch /var/log/elasticsearch
sudo rm -f /etc/apt/sources.list.d/elastic-*.list
```

Confirm removal:

```bash
dpkg -l | grep elasticsearch
```

(should return nothing)

---

## 2) Add Elastic APT Repo & Install Latest 9.x

```bash
# prerequisites
sudo apt-get update
sudo apt-get install -y curl apt-transport-https gnupg

# add Elastic’s GPG key & repo
curl -fsSL https://artifacts.elastic.co/GPG-KEY-elasticsearch | \
  sudo gpg --dearmor -o /usr/share/keyrings/elastic.gpg

echo "deb [signed-by=/usr/share/keyrings/elastic.gpg] \
https://artifacts.elastic.co/packages/9.x/apt stable main" | \
  sudo tee /etc/apt/sources.list.d/elastic-9.x.list

sudo apt-get update
sudo apt-get install -y elasticsearch
```

---

## 3) Minimal HTTP-only Config

```bash
# set a small heap (adjust later if needed)
sudo mkdir -p /etc/elasticsearch/jvm.options.d
echo -e "-Xms256m\n-Xmx256m" | \
  sudo tee /etc/elasticsearch/jvm.options.d/heap.options

# backup the default config
sudo cp /etc/elasticsearch/elasticsearch.yml \
  /etc/elasticsearch/elasticsearch.yml.bak.$(date +%s)

# overwrite with minimal dev config
sudo tee /etc/elasticsearch/elasticsearch.yml >/dev/null <<'YML'
cluster.name: elasticsearch
node.name: ${HOSTNAME}
path.data: /var/lib/elasticsearch
path.logs: /var/log/elasticsearch
network.host: 127.0.0.1
http.port: 9200
discovery.type: single-node
bootstrap.memory_lock: false

# disable security (plain HTTP, no TLS)
xpack.security.enabled: false
xpack.security.http.ssl.enabled: false
xpack.security.transport.ssl.enabled: false
xpack.ml.enabled: false
YML

# fix permissions
sudo chown -R elasticsearch:elasticsearch \
  /var/lib/elasticsearch /var/log/elasticsearch
```

---

## 4) Kernel Setting (Required)

```bash
echo 'vm.max_map_count=262144' | \
  sudo tee /etc/sysctl.d/99-elasticsearch.conf
sudo sysctl --system
```

---

## 5) Start Elasticsearch

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now elasticsearch
```

Check status:

```bash
systemctl status --no-pager elasticsearch
```

---

## 6) Verify HTTP Endpoint

```bash
curl http://127.0.0.1:9200
```

✅ Expected: JSON banner with cluster name and version.

---

## 7) Access from Windows Browser

By default, ES is bound to `127.0.0.1` inside WSL. To make it visible in your Windows browser:

```bash
sudo sed -i 's/^network\.host: .*/network.host: 0.0.0.0/' /etc/elasticsearch/elasticsearch.yml
sudo systemctl restart elasticsearch
```

Now open in your browser:

```
http://localhost:9200
```

---

## 8) (Optional) GUI with ElasticVue

If you want a lightweight GUI:

1. Install **ElasticVue** from the Chrome Web Store.
2. Add a cluster with URL:

   ```
   http://127.0.0.1:9200
   ```
3. No auth is required (since security is disabled).