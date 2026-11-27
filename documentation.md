# Documentation — Déploiement GitOps d'OpenJarvis sur K3s

Cette documentation décrit l'architecture déployée, la configuration GitOps (ArgoCD), les procédures d'exploitation, de mise à jour et les résultats des tests réalisés sur **https://jarvis.xelnagas.fr**.

---

## 1. Vue d'ensemble de l'infrastructure

| Élément | Valeur |
|---|---|
| **URL publique** | `https://jarvis.xelnagas.fr` |
| **Dashboard d'économies** | `https://jarvis.xelnagas.fr/dashboard` |
| **API OpenAI-compatible** | `https://jarvis.xelnagas.fr/v1/chat/completions` |
| **DNS (Gandi LiveDNS)** | `jarvis.xelnagas.fr` (`A` → `176.174.171.119`, TTL `300s`) |
| **Cluster K3s / Nœud principal** | `linux2` (`192.168.1.150`, amd64, 24 CPU, 32 GiB RAM, RTX 3070) |
| **Namespace Kubernetes** | `openjarvis` |
| **Déploiement GitOps** | ArgoCD Application `openjarvis` (`prune: true`, `selfHeal: true`) |
| **Dépôt Git source** | `https://github.com/xelnagas/OpenJarvis.git` (branche `main`, chemin `k8s/`) |
| **Registre Docker interne** | `192.168.1.201:5000/openjarvis:latest` |
| **Ingress & TLS** | Traefik (`192.168.1.201`) + cert-manager (`letsencrypt-prod`, secret `openjarvis-tls`) |
| **Moteur d'inférence** | Ollama (`ollama/ollama:0.30.10`, modèle `qwen3:4b` installé sur `nfs-client`) |

### Schéma d'architecture

```text
Client (Navigateur / API OpenAI)
        │
        ▼  HTTPS / WSS (TLS Let's Encrypt — openjarvis-tls)
┌──────────────────────────────────────────────────────────┐
│  Traefik Ingress (jarvis.xelnagas.fr → 192.168.1.201)    │
│  Middleware: openjarvis-redirect-https (HTTP 308 → HTTPS)│
└────────────────────────────┬─────────────────────────────┘
                             │ HTTP :80 → :8000
                             ▼
┌──────────────────────────────────────────────────────────┐
│  Pod: openjarvis (node: linux2, UID/GID 10001 non-root)  │
│  • Image: 192.168.1.201:5000/openjarvis:latest           │
│  • FastAPI + React PWA + extensions Rust (openjarvis_rust│
│  • Auth: Secret openjarvis-secrets (OPENJARVIS_API_KEY)  │
│  • PVC: openjarvis-data-pvc (10Gi local-path)            │
│    → /home/openjarvis/.openjarvis (SQLite: memory/traces)│
└────────────────────────────┬─────────────────────────────┘
                             │ HTTP :11434 (NetworkPolicy restreinte)
                             ▼
┌──────────────────────────────────────────────────────────┐
│  Pod: ollama (node: linux2, runtimeClassName: nvidia)    │
│  • Image: ollama/ollama:0.30.10 (digest épinglé)         │
│  • Modèle: qwen3:4b (2.5 GB, compatible VRAM RTX 3070)   │
│  • PVC: ollama-models-pvc (50Gi nfs-client)              │
│    → /root/.ollama                                       │
└──────────────────────────────────────────────────────────┘
```

---

## 2. Manifestes GitOps

Tous les manifestes Kubernetes sont versionnés dans le dépôt :

- `k8s/configmap.yaml` : variables de configuration (`OPENJARVIS_ENGINE_DEFAULT=ollama`, `OLLAMA_HOST=http://ollama:11434`).
- `k8s/pvc.yaml` : volumes persistants (`openjarvis-data-pvc` 10 Gi `local-path` pour SQLite, `ollama-models-pvc` 50 Gi `nfs-client` pour les modèles).
- `k8s/ollama.yaml` : `Deployment` (`replicas: 1`, `Recreate`, `runtimeClassName: nvidia`, `nodeSelector: linux2 / nvidia-gpu`) et `Service` ClusterIP `ollama:11434`.
- `k8s/openjarvis.yaml` : `Deployment` (`replicas: 1`, `Recreate`, `initContainer` `fix-data-permissions` pour `chown 10001:10001` sur `/home/openjarvis/.openjarvis`, conteneur applicatif non-root UID 10001) et `Service` ClusterIP `openjarvis:80`.
- `k8s/ingress.yaml` : `Middleware` Traefik `openjarvis-redirect-https` et `Ingress` `openjarvis-ingress` avec `cert-manager.io/cluster-issuer: letsencrypt-prod`.
- `k8s/networkpolicy.yaml` : `NetworkPolicy` `ollama-allow-openjarvis-only` autorisant uniquement le pod `openjarvis` à joindre `ollama:11434`.
- `k8s-argocd/application.yaml` : définition de l'Application ArgoCD `openjarvis` (dans le namespace `argocd`).

### Gestion des secrets (hors Git)
La clé API `OPENJARVIS_API_KEY` n'est **jamais** stockée dans Git. Elle réside uniquement dans le secret Kubernetes `openjarvis/openjarvis-secrets`.

Pour récupérer la clé API en cas de besoin :
```bash
kubectl -n openjarvis get secret openjarvis-secrets \
  -o jsonpath='{.data.OPENJARVIS_API_KEY}' | base64 -d
```

Pour effectuer une rotation de clé API :
```bash
NEW_KEY=$(openssl rand -hex 32)
kubectl -n openjarvis create secret generic openjarvis-secrets \
  --from-literal=OPENJARVIS_API_KEY="$NEW_KEY" \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl -n openjarvis rollout restart deployment/openjarvis
```

---

## 3. Utilisation

### Interface Web (Chat & Dashboard)
- **Chat Web (React PWA)** : `https://jarvis.xelnagas.fr/`
  Lors de la première connexion, saisir la clé API (`OPENJARVIS_API_KEY`) dans les paramètres de connexion de l'interface si demandé.
- **Dashboard d'économies & télémétrie** : `https://jarvis.xelnagas.fr/dashboard`

### API compatible OpenAI (curl)
```bash
export OPENJARVIS_API_KEY="<votre_cle>"

# Lister les modèles disponibles
curl -H "Authorization: Bearer $OPENJARVIS_API_KEY" \
  https://jarvis.xelnagas.fr/v1/models

# Requête chat (streaming SSE)
curl -N https://jarvis.xelnagas.fr/v1/chat/completions \
  -H "Authorization: Bearer $OPENJARVIS_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "model": "qwen3:8b",
    "messages": [{"role": "user", "content": "Bonjour !"}],
    "stream": true
  }'
```

### API compatible OpenAI (Python)
```python
from openai import OpenAI

client = OpenAI(
    base_url="https://jarvis.xelnagas.fr/v1",
    api_key="<votre_cle>",
)

resp = client.chat.completions.create(
    model="qwen3:8b",
    messages=[{"role": "user", "content": "Résume l'architecture K3s en 2 phrases."}],
)
print(resp.choices[0].message.content)
```

---

## 4. Exploitation & Maintenance

### Gérer les modèles Ollama
```bash
# Lister les modèles installés
kubectl -n openjarvis exec deploy/ollama -- ollama list

# Télécharger un nouveau modèle
kubectl -n openjarvis exec deploy/ollama -- ollama pull qwen3:4b

# Voir les modèles chargés en mémoire (CPU/GPU)
kubectl -n openjarvis exec deploy/ollama -- ollama ps
```

> **Note VRAM RTX 3070 (8 Go)** : le nœud `linux2` partage sa RTX 3070 avec `frigate`. Avec un contexte par défaut de `16384` tokens, `qwen3:8b` demande ~7,9 Go et peut basculer sur le CPU (24 cœurs). Pour forcer un chargement 100 % GPU VRAM, utiliser un modèle plus compact (`qwen3:4b` ou `llama3.2:3b`) ou ajouter `OLLAMA_CONTEXT_LENGTH: "4096"` dans `k8s/ollama.yaml`.

### Reconstruire et déployer une nouvelle version d'OpenJarvis
Après un `git push` sur `main`, reconstruire l'image directement sur `linux2` via Kaniko :
```bash
kubectl -n default delete job build-openjarvis-image --ignore-not-found
cat <<'EOF' | kubectl apply -f -
apiVersion: batch/v1
kind: Job
metadata:
  name: build-openjarvis-image
  namespace: default
spec:
  backoffLimit: 1
  ttlSecondsAfterFinished: 1800
  template:
    spec:
      nodeSelector:
        kubernetes.io/hostname: linux2
      restartPolicy: Never
      containers:
        - name: kaniko
          image: gcr.io/kaniko-project/executor:v1.23.2
          args:
            - "--dockerfile=deploy/docker/Dockerfile"
            - "--context=git://github.com/xelnagas/OpenJarvis.git#refs/heads/main"
            - "--destination=192.168.1.201:5000/openjarvis:latest"
            - "--insecure"
            - "--skip-tls-verify"
            - "--snapshot-mode=redo"
            - "--use-new-run"
EOF
kubectl -n default wait --for=condition=complete job/build-openjarvis-image --timeout=25m
kubectl -n openjarvis rollout restart deployment/openjarvis
```

### Vérifier l'état ArgoCD et les logs
```bash
kubectl -n argocd get app openjarvis
kubectl -n openjarvis get pods,pvc,ingress,certificate
kubectl -n openjarvis logs deploy/openjarvis --tail=100
kubectl -n openjarvis logs deploy/ollama --tail=100
```

### Sauvegarde des données
Les données persistantes (mémoire, traces, télémétrie, tâches planifiées) se trouvent dans le PVC `openjarvis-data-pvc` (`/home/openjarvis/.openjarvis`) :
```bash
kubectl -n openjarvis exec deploy/openjarvis -- ls -la /home/openjarvis/.openjarvis
```

---

## 5. Rapport de tests (validation post-déploiement)

Tous les tests ci-dessous ont été exécutés et validés après le déploiement :

| Test | Résultat | Détails |
|---|---|---|
| **ArgoCD GitOps** | **PASS** | Application `openjarvis` : `Synced` / `Healthy` |
| **Pods & Stockage** | **PASS** | `ollama` (`1/1 Running`) + `openjarvis` (`1/1 Running`) sur `linux2`, PVCs `Bound` |
| **Résolution DNS** | **PASS** | `jarvis.xelnagas.fr` → `176.174.171.119` (TTL 300s) |
| **Redirection HTTP → HTTPS** | **PASS** | `http://jarvis.xelnagas.fr/health` → `HTTP 308` vers `https://jarvis.xelnagas.fr/health` |
| **Certificat TLS** | **PASS** | `certificate/openjarvis-tls` `READY=True` (Let's Encrypt) |
| **Healthcheck HTTPS** | **PASS** | `GET https://jarvis.xelnagas.fr/health` → `HTTP 200 {"status":"ok"}` |
| **Sécurité / Auth API** | **PASS** | `GET /v1/models` sans clé → `HTTP 401` ; avec `Bearer` → `HTTP 200` (`qwen3:8b` listé) |
| **Inférence (non-streaming)** | **PASS** | `POST /v1/chat/completions` (`qwen3:8b`) → réponse `"OK OpenJarvis K3s"` |
| **Inférence (streaming SSE)** | **PASS** | `POST /v1/chat/completions` (`stream: true`) → chunks `data:` + `data: [DONE]` |
| **Interface Web & Dashboard** | **PASS** | `GET /` → `HTTP 200` ; `GET /dashboard` → `HTTP 200` |
