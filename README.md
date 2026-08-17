# NLWeb for Azure

自分の Azure サブスクリプションのリソースと Azure Portal のドキュメントを **自然言語で横断検索** できるようにする [NLWeb](https://github.com/nlweb-ai/NLWeb) インスタンスです。

2 つのデータソースを Schema.org 形式に変換してベクトル DB に取り込み、Web UI・REST API・**MCP サーバー**の 3 つの経路で問い合わせられます。

| サイト | 内容 | ソース |
|---|---|---|
| `azure-resources` | サブスクリプションの実リソース | Azure Resource Graph |
| `azure-portal-docs` | Azure Portal の使い方 | Microsoft Learn |

質問に応じて NLWeb が自動で振り分けます。

```
「AKS クラスターはある？」          → 実リソースから回答
「ダッシュボードの作り方は？」      → ドキュメントから回答
「eastus2 の AI リソースを教えて」 → 実リソースから回答
```

## アーキテクチャ

```mermaid
flowchart LR
    ARG[Azure Resource Graph] --> EX1[azure_resources_to_schema.py]
    LRN[Microsoft Learn] --> EX2[learn_docs_to_schema.py]
    EX1 -->|Schema.org JSON| Q[(Qdrant local)]
    EX2 -->|Schema.org JSON| Q
    Q --> NL[NLWeb aiohttp]
    AOAI[Azure OpenAI<br/>chat + embedding] --- NL
    NL --> UI[Web UI]
    NL --> MCP[MCP /mcp]
    NL --> API[REST /ask]
```

## リポジトリ構成

| パス | 内容 |
|---|---|
| `ingest/azure_resources_to_schema.py` | Resource Graph → Schema.org 変換（機密値はマスク） |
| `ingest/learn_docs_to_schema.py` | Microsoft Learn の TOC → Schema.org 変換 |
| `ingest/refresh.sh` | 両サイトの再エクスポート＋再投入 |
| `deploy/Dockerfile` | Container Apps 用イメージ |
| `deploy/nlweb-config.patch` | NLWeb クローンに当てる設定変更 |
| `deploy/env.example` | `nlweb/.env` のテンプレート |
| `.vscode/mcp.json` | VS Code の MCP サーバー登録 |

`nlweb/`（NLWeb クローン）と `data/`（エクスポート結果）は `.gitignore` 済みです。

## 前提条件

- Python 3.12
- Azure CLI（`az login` 済み）
- Azure OpenAI アカウント（同一アカウントに以下 2 つのデプロイが必要）
  - チャットモデル: `gpt-4.1` または `gpt-4.1-mini`
  - 埋め込みモデル: `text-embedding-3-small`
- 呼び出し元 ID に `Cognitive Services OpenAI User` ロール

## セットアップ

### 1. NLWeb を取得して設定を適用

```bash
git clone --depth 1 https://github.com/nlweb-ai/NLWeb.git nlweb
git -C nlweb apply ../deploy/nlweb-config.patch

python3 -m venv nlweb/.venv
source nlweb/.venv/bin/activate
pip install -r nlweb/AskAgent/python/requirements.txt

cp deploy/env.example nlweb/.env   # AZURE_OPENAI_ENDPOINT を自分のものに書き換える
```

`nlweb-config.patch` の内容:

| ファイル | 変更 | 理由 |
|---|---|---|
| `config/config_llm.yaml` | `low: gpt-4.1` | 単一デプロイ構成に合わせる |
| `config/config_nlweb.yaml` | `aggregation_enabled: false` | **ローカルの複数サイトを横断検索するため**（後述） |
| `config/config_retrieval.yaml` | `nlweb_west` / `shopify` を無効化 | 資格情報がないため |
| `config/sites.xml` | `azure-resources` / `azure-portal-docs` を追加 | サイト説明の登録 |
| `requirements.txt` | パスを `AskAgent/python` に修正 | 上流のパスが古い |
| `.dockerignore` | `.venv/` を追加 | ビルドコンテキスト削減 |

### 2. 疎通確認

```bash
cd nlweb/AskAgent/python && python testing/check_connectivity.py
```

LLM と Embedding が ✅ になれば OK です。Retriever はコレクションが空のうちは ❌ になります。

### 3. データを取り込む

```bash
./ingest/refresh.sh
```

内部では次を実行します。

```bash
# 実リソース
python ingest/azure_resources_to_schema.py --output data/azure_resources.txt --include-containers
python -m data_loading.db_load data/azure_resources.txt azure-resources \
  --delete-site --force-recompute --batch-size 25

# Azure Portal ドキュメント
python ingest/learn_docs_to_schema.py --output data/azure_portal_docs.txt --locale ja-jp
python -m data_loading.db_load data/azure_portal_docs.txt azure-portal-docs \
  --delete-site --force-recompute --batch-size 25
```

> `--batch-size 25` は必須です。既定の 100 だと埋め込みバッチが 60 秒でタイムアウトします。

> ローカル Qdrant は単一ライターです。サーバー起動中は `db_load` が失敗するため、
> `refresh.sh` は起動中を検知して停止します。

他の docset を追加することもできます。

```bash
python ingest/learn_docs_to_schema.py --docset azure/azure-monitor --output data/monitor.txt
python -m data_loading.db_load data/monitor.txt azure-monitor-docs --batch-size 25
```

### 4. 起動

```bash
cd nlweb/AskAgent/python && python app-aiohttp.py
```

- Web UI: http://localhost:8000/
- REST: `GET /ask?query=...&site=azure-resources&streaming=false`
- MCP: `POST /mcp`（JSON-RPC / tools: `ask`, `list_sites`, `who`）

VS Code は `.vscode/mcp.json` により `nlweb-azure-resources` として認識します。

## Azure へのデプロイ（Container Apps）

```bash
RG=rg-nlweb-azres; LOC=japaneast
ACR="acrnlweb$(openssl rand -hex 4)"

az group create -n $RG -l $LOC
az acr create -n $ACR -g $RG -l $LOC --sku Basic --admin-enabled false
az acr build -r $ACR -t nlweb-azres:v1 -f deploy/Dockerfile nlweb

az containerapp env create -n cae-nlweb-azres -g $RG -l $LOC
az containerapp create -n nlweb-azres -g $RG --environment cae-nlweb-azres \
  --image mcr.microsoft.com/k8se/quickstart:latest \
  --target-port 8000 --ingress external \
  --min-replicas 1 --max-replicas 1 --cpu 1.0 --memory 2.0Gi --system-assigned

# マネージド ID に ACR Pull と Azure OpenAI User を付与
MI=$(az containerapp show -n nlweb-azres -g $RG --query identity.principalId -o tsv)
az role assignment create --assignee-object-id $MI --assignee-principal-type ServicePrincipal \
  --role AcrPull --scope $(az acr show -n $ACR --query id -o tsv)
az role assignment create --assignee-object-id $MI --assignee-principal-type ServicePrincipal \
  --role "Cognitive Services OpenAI User" --scope <your-aoai-resource-id>

az containerapp registry set -n nlweb-azres -g $RG --server "$ACR.azurecr.io" --identity system
az containerapp update -n nlweb-azres -g $RG --image "$ACR.azurecr.io/nlweb-azres:v1" \
  --set-env-vars AZURE_OPENAI_ENDPOINT="https://<your-aoai>.cognitiveservices.azure.com/" \
                 AZURE_OPENAI_AUTH_METHOD=azure_ad \
                 AZURE_OPENAI_API_KEY=unused-azure-ad-auth \
                 NLWEB_LOGGING_PROFILE=production
```

ベクトル DB（約 4 MB）はイメージに焼き込まれるため、クラウド側でのデータ投入は不要です。
リソースの変更を反映するには `refresh.sh` → `az acr build` → `az containerapp update` を再実行します。

> **App Service ではなく Container Apps を使う理由**: App Service は専用プラン（F1 を含む）で
> VM クォータを消費します。サンドボックス系サブスクリプションでは割り当てが 0 のことがあり、
> その場合どの SKU も作成できません。Container Apps はサーバーレスなので影響を受けません。

### アクセス制御（Entra ID / Easy Auth）

```bash
FQDN=$(az containerapp show -n nlweb-azres -g $RG --query properties.configuration.ingress.fqdn -o tsv)
TENANT=$(az account show --query tenantId -o tsv)

APPID=$(az ad app create --display-name "nlweb-azres-auth" --sign-in-audience AzureADMyOrg \
  --web-redirect-uris "https://$FQDN/.auth/login/aad/callback" --query appId -o tsv)
az ad sp create --id $APPID

# ID トークンの暗黙的発行を有効化（az ad app create では有効にならない）
OBJID=$(az ad app show --id $APPID --query id -o tsv)
az rest --method PATCH --url "https://graph.microsoft.com/v1.0/applications/$OBJID" \
  --headers "Content-Type=application/json" \
  --body '{"web":{"implicitGrantSettings":{"enableIdTokenIssuance":true}}}'

SECRET=$(az ad app credential reset --id $APPID --append --years 1 --query password -o tsv)
az containerapp secret set -n nlweb-azres -g $RG \
  --secrets microsoft-provider-authentication-secret="$SECRET"
unset SECRET

az containerapp auth microsoft update -n nlweb-azres -g $RG \
  --client-id $APPID \
  --client-secret-name microsoft-provider-authentication-secret \
  --issuer "https://login.microsoftonline.com/$TENANT/v2.0" --yes
az containerapp auth update -n nlweb-azres -g $RG \
  --unauthenticated-client-action RedirectToLoginPage \
  --redirect-provider azureactivedirectory
```

## セキュリティ

- **公開エンドポイントは必ず認証で保護してください。** このアプリは Azure リソースの一覧
  （名前・リソースグループ・リージョン・SKU・タグ・構成値）を返します。
- エクスポート時、`key` / `password` / `secret` / `credential` / `token` /
  `connectionString` / `sas` / `certificate` などにマッチするプロパティ名は除外されます
  （`SECRET_KEY_PATTERN`）。
- `data/azure_resources.txt` は実インベントリそのものです。`.gitignore` 済みですが、
  共有時は取り扱いに注意してください。
- Azure OpenAI へはキーではなく Entra ID（ローカルは `az login`、クラウドはマネージド ID）で
  認証します。テナントポリシーで `disableLocalAuth: true` が強制される環境にも対応します。

## トラブルシューティング

### "No answers were found for your query."

原因が 2 つあります。

**1. `aggregation_enabled: true`（上流の既定値）**

UI は `site=all` を送ります。aggregation が有効だと**フェデレーション検索**と解釈され、
`/who` で「どの外部 NLWeb サイトが答えられるか」を探しに行き、候補 0 件となって
ローカルのベクトル DB を一度も検索せずに終了します。

```
=== WHO RANKING: Filtered to 0 results with score > 51 ===
```

→ `aggregation_enabled: false`（`nlweb-config.patch` に含まれます）。
この設定でも `site=all` は**ローカルの全サイトを一括検索**するので、
複数サイトの横断検索は問題なく動作します。

**2. ランキング LLM のスロットリング**

NLWeb は 1 アイテムにつき 1 回の LLM 呼び出しを約 50 件並列で投げ、
プロンプトにはアイテムの JSON 全体が入ります。1 クエリで 75K トークン程度を消費するため、
デプロイ容量が小さいと `core/llm.py` の既定タイムアウト 8 秒で全滅します。

```
LLM call timed out after 8s with provider azure_openai
```

症状は「結果件数が毎回ぶれる」（10 → 3 → 1 など）。チャットモデルの容量を増やしてください。

```bash
az cognitiveservices account deployment create -n <account> -g <rg> \
  --deployment-name gpt-4.1 --model-name gpt-4.1 --model-version 2025-04-14 \
  --model-format OpenAI --sku-name GlobalStandard --sku-capacity 500
```

1 クエリあたりのトークン量を減らすには
`ingest/azure_resources_to_schema.py` の `MAX_ITEM_CHARS` を下げます。

### GPT-5 系モデルは使えません

NLWeb は `temperature=0.7` と `max_tokens` を送りますが、GPT-5 系は両方を拒否します
（`max_completion_tokens` 必須、`temperature` は 1 のみ）。
`gpt-4.1` / `gpt-4.1-mini` を使ってください。

### ブラウザ以外からは常に 401

Container Apps の Easy Auth は User-Agent でブラウザ判定します。
ブラウザには 302（ログインへリダイレクト）、curl や MCP クライアントには 401 を返します。
プログラムから使う場合はローカルインスタンスを利用してください。

### 埋め込みが途中で失敗する

`db_load` の埋め込みバッチは 60 秒でタイムアウトします。`--batch-size 25` を指定してください。

## ライセンス

このリポジトリのコードは MIT License です。[NLWeb](https://github.com/nlweb-ai/NLWeb) も MIT License です。
