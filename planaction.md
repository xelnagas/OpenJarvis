# Plan d'action — Déploiement d'OpenJarvis sur K3s

Ce document détaille les étapes concrètes pour déployer l'infrastructure **OpenJarvis** (API FastAPI compatible OpenAI + interface Web React PWA + moteur d'inférence local **Ollama**) sur un cluster **K3s**.

---

## 1. Architecture cible sur K3s

```text
Internet / LAN
      │
      ▼ (HTTPS / WSS — TLS cert-manager)
┌─────────────────────────────────────────────┐
│  Traefik Ingress (inclus par défaut K3s)    │
│  • SSE streaming (buffering désactivé)      │
│  • WebSockets (/v1/chat/stream, /events)    │
└─────────────────────┬───────────────────────┘
                      │ HTTP :8000
                      ▼
┌─────────────────────────────────────────────┐
│  Deployment: openjarvis (replicas: 1)       │
│  • Image: openjarvis:latest (API + SPA)     │
│  • UID/GID: 10001 (utilisateur non-root)    │
│  • Secret: OPENJARVIS_API_KEY               │
│  • ConfigMap: config.toml (optionnel)       │
│  • PVC: /home/openjarvis/.openjarvis (RWO)  │
└─────────────────────┬───────────────────────┘
                      │ HTTP :11434 (ClusterIP)
                      ▼
┌─────────────────────────────────────────────┐
│  Deployment: ollama (replicas: 1)           │
│  • Image: ollama/ollama:0.30.10             │
│  • CPU ou GPU (nvidia-device-plugin)        │
│  • PVC: /root/.ollama (RWO, 30–100 Gi)      │
└─────────────────────────────────────────────┘
```

### Points techniques clés issus du dépôt
- **Frontend intégré** : le `deploy/docker/Dockerfile` compile déjà l'interface React (`frontend/`) dans `src/openjarvis/server/static/` et les extensions Rust (`openjarvis_rust`). Une seule image sert l'API (`/v1/*`, `/api/*`, `/dashboard`, `/health`) et l'UI Web.
- **Utilisateur non-root (`10001:10001`)** : le conteneur tourne sous l'utilisateur `openjarvis` avec `HOME=/home/openjarvis`. Le volume persistant doit être monté sur `/home/openjarvis/.openjarvis` avec `fsGroup: 10001`.
- **Clé API obligatoire** : le serveur écoutant sur `0.0.0.0:8000`, il **refuse de démarrer** sans la variable `OPENJARVIS_API_KEY`.
- **Bases SQLite locales** : `memory.db`, `traces.db`, `telemetry.db` et `scheduler.db` utilisent SQLite. Il faut donc déployer `openjarvis` en **1 seul replica** avec la stratégie `Recreate` (`ReadWriteOnce`).

---

## 2. Prérequis & Préparation (Phase 1)

- [ ] **Vérifier le cluster K3s** :
  ```bash
  kubectl get nodes -o wide
  kubectl get storageclass
  ```
- [ ] **Choisir la StorageClass** pour les volumes persistants (ex. `local-path` par défaut sur K3s, ou Longhorn/NFS si multi-nœuds).
- [ ] **Préparer un registre d'images** (au choix) :
  - **Option A (recommandée)** : pousser l'image sur un registre privé (Harbor, registry local, GHCR).
  - **Option B (mono-nœud / rapide)** : importer l'image directement dans containerd via `k3s ctr images import`.
- [ ] **Décider de la stratégie GPU (si un nœud possède un GPU NVIDIA)** :
  - Installer le **NVIDIA Container Toolkit** sur le nœud hôte et le configurer pour containerd K3s (`/var/lib/rancher/k3s/agent/etc/containerd/config.toml.tmpl`).
  - Déployer le `nvidia-device-plugin` et vérifier `kubectl describe node | grep nvidia.com/gpu`.
  - *(Sans GPU, Ollama tourne sur CPU avec des modèles légers quantizés type `qwen3:4b` ou `llama3.2:3b`, ou vous pouvez configurer un fallback cloud dans `config.toml`.)*
- [ ] **Préparer le nom de domaine et TLS** :
  - Créer l'entrée DNS (ex. `jarvis.mondomaine.tld` → IP du cluster K3s).
  - Vérifier que **cert-manager** (ou vos certificats TLS) est opérationnel pour servir `https://` et `wss://`.

---

## 3. Construction et publication de l'image Docker (Phase 2)

- [ ] **Construire l'image depuis la racine du dépôt** (architecture cible du cluster, ex. `linux/amd64` ou `linux/arm64`) :
  ```bash
  docker build -f deploy/docker/Dockerfile -t <votre-registry>/openjarvis:1.0.0 .
  ```
  *(Si besoin d'extras comme `inference-vllm`, `memory-faiss` ou `speech`, adapter l'étape `uv export` du `Dockerfile`.)*
- [ ] **Pousser l'image vers votre registre** :
  ```bash
  docker push <votre-registry>/openjarvis:1.0.0
  ```
  *(Ou en mono-nœud sans registre : `docker save openjarvis:1.0.0 | sudo k3s ctr images import -`.)*

---

## 4. Création des manifestes Kubernetes / K3s (Phase 3)

Créer un dossier dédié (ex. `deploy/k3s/`) contenant les manifestes suivants :

### 4.1 Namespace & Secrets (`00-namespace-secrets.yaml`)
- [ ] Créer le namespace `openjarvis`.
- [ ] Générer une clé API robuste :
  ```bash
  openssl rand -hex 32
  ```
- [ ] Créer le Secret Kubernetes (ne pas commiter la vraie clé en clair — utiliser SealedSecrets, SOPS ou `kubectl create secret`) :
  ```bash
  kubectl create namespace openjarvis
  kubectl -n openjarvis create secret generic openjarvis-secrets \
    --from-literal=OPENJARVIS_API_KEY="<CLE_GENEREE>"
  ```
  *(Optionnel : ajouter `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, tokens Telegram/Discord/Slack si utilisés.)*

### 4.2 Configuration personnalisée (`01-configmap.yaml`)
- [ ] Créer une `ConfigMap` contenant `config.toml` si vous souhaitez personnaliser le modèle par défaut, l'agent (`orchestrator`, `simple`, etc.), les outils ou les canaux :
  ```yaml
  apiVersion: v1
  kind: ConfigMap
  metadata:
    name: openjarvis-config
    namespace: openjarvis
  data:
    config.toml: |
      [engine]
      default = "ollama"

      [engine.ollama]
      host = "http://ollama:11434"

      [server]
      host = "0.0.0.0"
      port = 8000
      agent = "orchestrator"
  ```
  *(Monter ce fichier via `subPath: config.toml` dans `/home/openjarvis/.openjarvis/config.toml` ou laisser le serveur le générer sur le PVC.)*

### 4.3 Stockage persistant (`02-pvc.yaml`)
- [ ] Créer deux `PersistentVolumeClaim` (`ReadWriteOnce`) :
  - `ollama-models-pvc` : **30 Gi à 100 Gi** (selon le nombre et la taille des modèles LLM).
  - `openjarvis-data-pvc` : **5 Gi à 20 Gi** (bases SQLite `memory.db`, `traces.db`, `telemetry.db`, sessions, skills).

### 4.4 Déploiement d'Ollama (`03-ollama.yaml`)
- [ ] Déployer `ollama/ollama:0.30.10` (`replicas: 1`, `strategy: Recreate`) :
  - Monter `ollama-models-pvc` sur `/root/.ollama`.
  - Exposer un `Service` interne `ClusterIP` nommé `ollama` sur le port `11434`.
  - Définir les `resources.requests` / `limits` (RAM suffisante pour charger le modèle, + `nvidia.com/gpu: 1` et `runtimeClassName: nvidia` si GPU disponible).
  - Configurer `readinessProbe` / `livenessProbe` sur `httpGet /api/tags` (port `11434`).

### 4.5 Déploiement d'OpenJarvis (`04-openjarvis.yaml`)
- [ ] Déployer votre image `openjarvis` (`replicas: 1`, `strategy: Recreate`) :
  - **`securityContext`** au niveau du Pod :
    ```yaml
    securityContext:
      runAsNonRoot: true
      runAsUser: 10001
      runAsGroup: 10001
      fsGroup: 10001
    ```
  - **Variables d'environnement** :
    - `OPENJARVIS_ENGINE_DEFAULT=ollama`
    - `OLLAMA_HOST=http://ollama:11434`
    - `OPENJARVIS_API_KEY` (via `secretKeyRef` sur `openjarvis-secrets`)
  - **Volume** : monter `openjarvis-data-pvc` sur `/home/openjarvis/.openjarvis`.
  - **Probes** :
    - `startupProbe` : `GET /health` sur port `8000` (ex. `periodSeconds: 5`, `failureThreshold: 24` pour laisser le temps à Ollama de démarrer).
    - `readinessProbe` : `GET /health` sur port `8000` (renvoie `200` si le moteur répond, `503` sinon).
    - `livenessProbe` : préférer `tcpSocket` sur le port `8000` (évite que K3s ne redémarre le pod `openjarvis` lors d'un simple redémarrage d'Ollama).
  - **Service** : `ClusterIP` nommé `openjarvis` sur le port `8000`.

### 4.6 Exposition Ingress & TLS (`05-ingress.yaml`)
- [ ] Configurer un `Ingress` (ou `IngressRoute` Traefik) vers `openjarvis:8000` avec :
  - **TLS activé** (`cert-manager.io/cluster-issuer: letsencrypt-prod` ou équivalent).
  - **Support WebSocket** (natif dans Traefik) pour `/v1/chat/stream` et `/v1/agents/events`.
  - **Support SSE (Server-Sent Events)** : configurer un `ServersTransport` Traefik (ou annotations Nginx si vous utilisez ingress-nginx : `proxy-buffering: "off"`, `proxy-read-timeout: "300"`) avec un `responseHeaderTimeout` adapté aux générations longues (ex. `300s`).

---

## 5. Déploiement & Initialisation des modèles (Phase 4)

- [ ] **Appliquer les manifestes** :
  ```bash
  kubectl apply -f deploy/k3s/
  ```
- [ ] **Vérifier le démarrage des pods** :
  ```bash
  kubectl -n openjarvis get pods -w
  kubectl -n openjarvis logs -l app=openjarvis --tail=100
  ```
- [ ] **Télécharger un premier modèle dans Ollama** :
  ```bash
  kubectl -n openjarvis exec deploy/ollama -- ollama pull qwen3:8b
  ```
  *(Adapter le modèle à vos ressources : ex. `qwen3:4b` ou `llama3.2:3b` sur CPU, `qwen3:8b` / `qwen3:14b` sur GPU.)*

---

## 6. Validation & Tests fonctionnels (Phase 5)

- [ ] **Vérifier le healthcheck** :
  ```bash
  curl -i https://jarvis.mondomaine.tld/health
  # Attendu : HTTP 200 {"status": "ok"}
  ```
- [ ] **Vérifier la liste des modèles (avec authentification Bearer)** :
  ```bash
  curl -H "Authorization: Bearer $OPENJARVIS_API_KEY" \
    https://jarvis.mondomaine.tld/v1/models
  ```
- [ ] **Tester une complétion en streaming (SSE)** :
  ```bash
  curl -N https://jarvis.mondomaine.tld/v1/chat/completions \
    -H "Authorization: Bearer $OPENJARVIS_API_KEY" \
    -H "Content-Type: application/json" \
    -d '{
      "model": "qwen3:8b",
      "messages": [{"role": "user", "content": "Bonjour, confirme que tout fonctionne."}],
      "stream": true
    }'
  ```
- [ ] **Tester l'interface Web & le Dashboard** :
  - Ouvrir `https://jarvis.mondomaine.tld/` dans un navigateur et vérifier le chat temps réel (WebSocket).
  - Ouvrir `https://jarvis.mondomaine.tld/dashboard` pour vérifier le suivi des économies / télémétrie.

---

## 7. Durcissement, Sécurité & Exploitation (Phase 6)

- [ ] **NetworkPolicies** : restreindre l'accès au pod `ollama:11434` uniquement depuis le pod `openjarvis` (ne jamais exposer Ollama sur Internet).
- [ ] **Sauvegardes (Backup)** : planifier une sauvegarde régulière du PVC `openjarvis-data-pvc` (les bases SQLite `memory.db`, `traces.db`, `telemetry.db`). *(Le PVC `ollama-models-pvc` peut être exclu des backups car les modèles sont re-téléchargeables.)*
- [ ] **Limites de ressources & OOM** : surveiller la consommation mémoire d'Ollama (`kubectl -n openjarvis top pods`) et ajuster `OLLAMA_MAX_LOADED_MODELS` / `OLLAMA_KEEP_ALIVE` si nécessaire.
- [ ] **Mises à jour** : versionner les manifestes dans Git (optionnel : déploiement GitOps via ArgoCD ou FluxCD) et épingler les tags/digests d'images pour des rollbacks fiables.
