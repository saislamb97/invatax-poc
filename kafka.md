# Kafka + Kafdrop on WSL Ubuntu (no Docker)

> Tested on WSL Ubuntu with Java 21.
> Keep all Kafka data on Linux side (`/home/...`), **not** `/mnt/c`.

---

## 0) Prereqs

```bash
sudo apt update
sudo apt install -y curl tar gnupg tmux
java --version    # should be OpenJDK >= 17 (21 is fine)
```

---

## 1) Install Apache Kafka 3.9.1 (KRaft mode, no ZooKeeper)

```bash
# folders
mkdir -p ~/kafka/src ~/kafka/data ~/kafka/logs ~/kafka/bin ~/kafka/config

# download & unpack (Scala 2.13)
cd ~/kafka/src
curl -LO https://downloads.apache.org/kafka/3.9.1/kafka_2.13-3.9.1.tgz
curl -LO https://downloads.apache.org/kafka/3.9.1/kafka_2.13-3.9.1.tgz.sha512
sha512sum -c kafka_2.13-3.9.1.tgz.sha512   # expect: OK
tar xzf kafka_2.13-3.9.1.tgz
ln -sfn ~/kafka/src/kafka_2.13-3.9.1 ~/kafka/current

# PATH helpers
cat <<'EOF' >> ~/.bashrc
export KAFKA_HOME="$HOME/kafka/current"
export PATH="$KAFKA_HOME/bin:$PATH"
EOF
source ~/.bashrc
```

Create config (adjust the username path if needed):

```bash
cat > ~/kafka/config/server.properties <<'EOF'
process.roles=broker,controller
node.id=1
controller.quorum.voters=1@localhost:9093

# listeners
listeners=PLAINTEXT://localhost:9092,CONTROLLER://localhost:9093
advertised.listeners=PLAINTEXT://localhost:9092
listener.security.protocol.map=CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT
controller.listener.names=CONTROLLER
inter.broker.listener.name=PLAINTEXT

# data dir (use your real username path)
log.dirs=/home/saisl/kafka/data

# single-node defaults
num.partitions=1
offsets.topic.replication.factor=1
transaction.state.log.replication.factor=1
transaction.state.log.min.isr=1

# QoL
group.initial.rebalance.delay.ms=0
auto.create.topics.enable=true
log.retention.hours=168
EOF
```

**Format KRaft storage (one-time):**

```bash
mkdir -p ~/kafka/data
rm -rf ~/kafka/data/*

export KAFKA_CFG=~/kafka/config/server.properties
export CLUSTER_ID=$(kafka-storage.sh random-uuid)
kafka-storage.sh format -t "$CLUSTER_ID" -c "$KAFKA_CFG"
```

**Quick start (foreground):**

```bash
kafka-server-start.sh ~/kafka/config/server.properties
# In another terminal: ss -tlnp | grep 9092   # should show Java listening
```

---

## 2) Install Kafdrop (lightweight GUI, no Docker)

Download the JAR (pick one approach):

```bash
# Option A: SourceForge mirror (explicit version avoids 404s)
wget "https://sourceforge.net/projects/kafdrop.mirror/files/4.2.0/kafdrop-4.2.0.jar/download" -O ~/kafdrop.jar

# (Or) Option B: Download the latest JAR from GitHub releases in a browser,
# save it as:  ~/kafdrop.jar
```

**Run (foreground):**

```bash
java -jar ~/kafdrop.jar --kafka.brokerConnect=localhost:9092 --server.port=9000
# open http://localhost:9000
```

---

## 3) Systemd services (autostart at boot)

> Requires **systemd enabled** in WSL. If not already: ensure `/etc/wsl.conf` contains:
>
> ```
> [boot]
> systemd=true
> ```
>
> Then fully restart WSL (`wsl --shutdown` from Windows PowerShell) and re-open Ubuntu.

### 3.1 Kafka service (system-wide)

Create `/etc/systemd/system/kafka.service`:

```bash
sudo tee /etc/systemd/system/kafka.service >/dev/null <<'EOF'
[Unit]
Description=Apache Kafka (KRaft) single-node
After=network.target
Wants=network.target

[Service]
Type=simple
User=saisl
WorkingDirectory=/home/saisl/kafka
Environment=KAFKA_HOME=/home/saisl/kafka/current
Environment=KAFKA_CFG=/home/saisl/kafka/config/server.properties
ExecStart=/home/saisl/kafka/current/bin/kafka-server-start.sh ${KAFKA_CFG}
ExecStop=/home/saisl/kafka/current/bin/kafka-server-stop.sh
Restart=on-failure
RestartSec=5
# File descriptor limit for lots of partitions
LimitNOFILE=100000

[Install]
WantedBy=multi-user.target
EOF
```

Reload + enable:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now kafka
```

**Logs:**

```bash
journalctl -u kafka -n 200 --no-pager
journalctl -u kafka -f
```

**Control:**

```bash
sudo systemctl status kafka
sudo systemctl restart kafka
sudo systemctl stop kafka
```

### 3.2 Kafdrop service (system-wide)

Create `/etc/systemd/system/kafdrop.service`:

```bash
sudo tee /etc/systemd/system/kafdrop.service >/dev/null <<'EOF'
[Unit]
Description=Kafdrop (Kafka Web UI)
After=network.target kafka.service
Wants=kafka.service

[Service]
Type=simple
User=saisl
WorkingDirectory=/home/saisl
ExecStart=/usr/bin/java -jar /home/saisl/kafdrop.jar \
  --kafka.brokerConnect=localhost:9092 \
  --server.port=9000
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
```

Reload + enable:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now kafdrop
```

**Logs:**

```bash
journalctl -u kafdrop -n 200 --no-pager
journalctl -u kafdrop -f
```

**Control:**

```bash
sudo systemctl status kafdrop
sudo systemctl restart kafdrop
sudo systemctl stop kafdrop
```

> Open the GUI at **[http://localhost:9000](http://localhost:9000)**.
> If it “spins”, confirm Kafka is up and listening on `localhost:9092` and that `kafdrop.service` points to that same address.

---

## 4) Common Kafka commands

### Topics

```bash
# list
kafka-topics.sh --bootstrap-server localhost:9092 --list

# create app topic (notifications)
kafka-topics.sh --bootstrap-server localhost:9092 \
  --create --topic notifications.events.v1 \
  --partitions 1 --replication-factor 1

# describe a topic
kafka-topics.sh --bootstrap-server localhost:9092 \
  --describe --topic notifications.events.v1
```

### Console test

```bash
# consumer (from beginning)
kafka-console-consumer.sh --bootstrap-server localhost:9092 \
  --topic notifications.events.v1 --from-beginning

# producer (type lines, press Enter)
kafka-console-producer.sh --bootstrap-server localhost:9092 \
  --topic notifications.events.v1
```

### Broker health

```bash
# port:
ss -tlnp | grep 9092
# process:
ps -ef | grep -i kafka | grep -v grep
```

---

## 5) Optional: tmux helpers (manual runs)

```bash
cat > ~/kafka/bin/start-kafka.sh <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
export KAFKA_HOME="$HOME/kafka/current"
export KAFKA_CFG="$HOME/kafka/config/server.properties"
mkdir -p "$HOME/kafka/logs"
tmux kill-session -t kafka 2>/dev/null || true
tmux new -d -s kafka "bash -lc '$KAFKA_HOME/bin/kafka-server-start.sh $KAFKA_CFG 2>&1 | tee -a $HOME/kafka/logs/kafka.out'"
echo "Kafka started in tmux session 'kafka'. Use: tmux attach -t kafka"
EOF
chmod +x ~/kafka/bin/start-kafka.sh

cat > ~/kafka/bin/stop-kafka.sh <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
export KAFKA_HOME="$HOME/kafka/current"
$KAFKA_HOME/bin/kafka-server-stop.sh || true
sleep 2
tmux kill-session -t kafka 2>/dev/null || true
echo "Kafka stopped."
EOF
chmod +x ~/kafka/bin/stop-kafka.sh
```

---

## 6) Troubleshooting

* **`No readable meta.properties` on start**
  You skipped KRaft format. Re-run:

  ```bash
  rm -rf ~/kafka/data/*
  export KAFKA_CFG=~/kafka/config/server.properties
  export CLUSTER_ID=$(kafka-storage.sh random-uuid)
  kafka-storage.sh format -t "$CLUSTER_ID" -c "$KAFKA_CFG"
  sudo systemctl restart kafka
  ```

* **GUI not loading topics**
  Ensure both Kafka and Kafdrop point to **`localhost:9092`** (as configured above):
  `journalctl -u kafdrop -n 200 --no-pager`

* **WSL perf**
  Keep `log.dirs` under `/home/...` (we do).

---

## 7) Clean stop / disable at boot

```bash
sudo systemctl disable --now kafdrop
sudo systemctl disable --now kafka
```