# NLWeb for Azure

自分の Azure サブスクリプションのリソースと Azure Portal のドキュメントを **自然言語で横断検索** できるようにする [NLWeb](https://github.com/nlweb-ai/NLWeb) インスタンスです。

5 つのデータソースを Schema.org 形式に変換してベクトル DB に取り込み、Web UI・REST API・**MCP サーバー**の 3 つの経路で問い合わせられます。

| サイト | 内容 | ソース |
|---|---|---|
| `azure-resources` | サブスクリプションの実リソース | Azure Resource Graph |
| `azure-advisor` | コスト・信頼性・性能の推奨事項 | Azure Advisor (ARG) |
| `azure-security` | セキュリティ評価の未対応項目 | Defender for Cloud (ARG) |
| `azure-changes` | 直近 14 日の変更履歴 | Resource Graph `resourcechanges` |
| `azure-portal-docs` | Azure Portal の使い方 | Microsoft Learn |

質問に応じて NLWeb が自動で振り分けます。

```
「AKS クラスターはある？」              → 実リソースから回答
「コストを削減できるものは？」      → Advisor の推奨事項から回答
「セキュリティで直すべきは？」      → Defender の評価から回答
「昨日何が変わった？」              → 変更履歴から回答
「ダッシュボードの作り方は？」      → ドキュメントから回答
```

さらに、検索だけでなく **2 つの Azure 専用ツール**を持ちます。

```
「MC_foundry-local の構成図を描いて」          → azure_diagram → Mermaid の依存関係図
「acr のイメージ一覧を見る az コマンドは？」 → azure_action → 実在するリソースに即した az コマンド
```

## アーキテクチャ

```mermaid
flowchart LR
    ARG[Azure Resource Graph<br/>resources / advisor / security / changes] --> EX1[azure_resources_to_schema.py<br/>azure_insights_to_schema.py]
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
| `ingest/azure_insights_to_schema.py` | Advisor / セキュリティ評価 / 変更履歴 → Schema.org 変換 |
| `ingest/learn_docs_to_schema.py` | Microsoft Learn の TOC → Schema.org 変換 |
| `ingest/refresh.sh` | 全サイトの再エクスポート＋再投入 |
| `deploy/Dockerfile` | Container Apps 用イメージ |
| `deploy/build.sh` | パッチ適用済みクローンからイメージをビルド（ACR / ローカル） |
| `deploy/nlweb-config.patch` | NLWeb クローンに当てる設定変更とカスタムツール |
| `deploy/setup-mcp-auth.sh` | ブラウザログイン＋MCP のベアラートークン認証を設定 |
| `deploy/env.example` | `nlweb/.env` のテンプレート |
| `deploy/mcp.json.example` | VS Code の MCP サーバー登録テンプレート（ローカル＋クラウド） |
| `tests/` | エクスポーターの単体テストとドキュメントの整合チェック |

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
| `config/config_nlweb.yaml` | `tool_selection_for_all_sites: true` | site=all でもカスタムツールを選べるようにする |
| `config/config_retrieval.yaml` | `nlweb_west` / `shopify` を無効化 | 資格情報がないため |
| `config/sites.xml` | 5 サイトを登録 | サイト説明の登録 |
| `config/tools.xml` | `azure_diagram` / `azure_action` を追加、`details` / `compare` を無効化 | Azure 専用ツール（後述） |
| `core/config.py` / `core/router.py` | `tool_selection_for_all_sites` の実装 | 上記設定を受けるため |
| `methods/azure_diagram.py` | 新規 | 依存関係を Mermaid で返すツール |
| `methods/azure_action.py` | 新規 | az コマンドを生成するツール |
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

# Advisor / セキュリティ評価 / 変更履歴
python ingest/azure_insights_to_schema.py --output-dir data --days 14
python -m data_loading.db_load data/azure_advisor.txt azure-advisor --delete-site --force-recompute --batch-size 25
python -m data_loading.db_load data/azure_security.txt azure-security --delete-site --force-recompute --batch-size 25
python -m data_loading.db_load data/azure_changes.txt azure-changes --delete-site --force-recompute --batch-size 25

# Azure Portal ドキュメント
python ingest/learn_docs_to_schema.py --output data/azure_portal_docs.txt --locale ja-jp
python -m data_loading.db_load data/azure_portal_docs.txt azure-portal-docs \
  --delete-site --force-recompute --batch-size 25
```

> `--batch-size 25` は必須です。既定の 100 だと埋め込みバッチが 60 秒でタイムアウトします。

> ローカル Qdrant は単一ライターです。サーバー起動中は `db_load` が失敗するため、
> `refresh.sh` は起動中を検知して停止します。

Advisor / セキュリティ / 変更履歴はいずれも Resource Graph の別テーブル
（`advisorresources` / `securityresources` / `resourcechanges`）から取得しているため、
追加の資格情報や API は不要です。

- セキュリティ評価は既定で `Unhealthy` のものだけを取り込みます（`--include-healthy` で全件）。
- 変更履歴の保持期間は Resource Graph 側の仕様で 14 日です。

他の docset を追加することもできます。

```bash
python ingest/learn_docs_to_schema.py --docset azure/azure-monitor --output data/monitor.txt
python -m data_loading.db_load data/monitor.txt azure-monitor-docs --batch-size 25
```

`--locale` を変えると、生成される説明文と `isPartOf` のラベルもそのロケールの言語になります
（`--collection` で明示的に上書きも可能）。

### 4. 起動

```bash
cd nlweb/AskAgent/python && python app-aiohttp.py
```

- Web UI: http://localhost:8000/
- REST: `GET /ask?query=...&site=azure-resources&streaming=false`
- MCP: `POST /mcp`（JSON-RPC / tools: `ask`, `list_sites`, `who`）

VS Code で使うには `deploy/mcp.json.example` を `.vscode/mcp.json` にコピーします
（`.vscode/` は `.gitignore` 済みです）。ローカルは `nlweb-azure-local` として認識されます。

## カスタムツール

NLWeb はクエリごとにツールを選びます。`config/tools.xml` に Azure 専用の 2 つを追加しています。

### `azure_diagram` — 依存関係を Mermaid で返す

「図にして」「構成図」「可視化」などの質問で選ばれます。
エクスポート済みのアイテムに含まれる ARM リソース ID を走査し、
検索結果の中で参照し合っているものを辺にします。**LLM を使わないので決定的かつ安価**です。

```
「AKS クラスター foundry-local のネットワーク構成を図にして」
→ 25 ノード / 20 エッジ（VM ↔ NIC、VNet → NSG、VM → ディスク、Private DNS → VNet など）
```

リソースグループごとに `subgraph` で囲い、つながっているノードを優先して 25 件に絞ります。

### `azure_action` — az コマンドを生成する

「コマンド」「どうやって」「手順」などの質問で選ばれます。
検索で見つかった**実在するリソースだけ**をコンテキストに入れて生成するので、
リソース名やリソースグループを幻覚しません。

- 調査目的なら読み取り専用コマンドのみ
- 変更を伴うコマンドには ⚠️ を付けて提示
- **NLWeb はコマンドを実行しません**。テキストとして返すだけです

> `site=all` のとき上流の NLWeb はツール選択をスキップして `search` に直行します。
> `tool_selection_for_all_sites: true` でこれを解除しています。
> あわせて、`site=all` ではプロンプト定義が見つからず空応答になる
> 汎用の `details` / `compare` ツールを無効化しています。

## テスト

```bash
python -m unittest discover -s tests -v
```

追加の依存関係は不要です（`get_token` が Azure SDK を遅延 import するため、資格情報なしで
エクスポーターを import できます）。`tests/test_ingest.py` はマスキング・サイズ制御・ポータル URL の
一意性・日英ラベルを、`tests/test_docs.py` は `docs/` と `docs/l10n/` の対訳の存在・見出し構造の一致・
相対リンクの解決を検証します。`.github/workflows/ci.yml` が PR ごとに同じ検証を実行します。

## Azure へのデプロイ（Container Apps）

```bash
RG=rg-nlweb-azres; LOC=japaneast
ACR="acrnlweb$(openssl rand -hex 4)"

az group create -n $RG -l $LOC
az acr create -n $ACR -g $RG -l $LOC --sku Basic --admin-enabled false
ACR=$ACR ./deploy/build.sh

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
リソースの変更を反映するには `refresh.sh` → `./deploy/build.sh` → `az containerapp update` を
再実行します。`build.sh` は `ACR` 未設定ならローカルの `docker build` にフォールバックし、
ベクトル DB が空のままビルドしようとした場合は停止します。

> **App Service ではなく Container Apps を使う理由**: App Service は専用プラン（F1 を含む）で
> VM クォータを消費します。サンドボックス系サブスクリプションでは割り当てが 0 のことがあり、
> その場合どの SKU も作成できません。Container Apps はサーバーレスなので影響を受けません。

### アクセス制御（Entra ID / Easy Auth）＋ MCP のベアラートークン

```bash
RG=rg-nlweb-azres APP=nlweb-azres ./deploy/setup-mcp-auth.sh
```

このスクリプトは 1 つのアプリ登録で **ブラウザログイン**と **MCP / REST のベアラートークン**の
両方を有効にします。

| 設定 | 目的 |
|---|---|
| `--web-redirect-uris .../.auth/login/aad/callback` | Easy Auth のコールバック |
| `--enable-id-token-issuance true` | Easy Auth は `code+id_token`（ハイブリッドフロー）を使う。**これが無いとブラウザログインが 401 になる** |
| `--identifier-uris api://<appId>` ＋ `access_as_user` スコープ | クライアントが `api://<appId>` 宛のトークンを要求できるようにする |
| `api.requestedAccessTokenVersion: 2` | 既定だと **v1 トークン**（`iss: sts.windows.net/...`）が発行され、v2.0 issuer で検証する Easy Auth が **403** で拒否する |
| `api.preAuthorizedApplications` に Azure CLI | 管理者同意なしで `az account get-access-token` が使えるようにする（開発用） |
| `validation.allowedAudiences` | Easy Auth がそのトークンを受け入れる |
| `defaultAuthorizationPolicy.allowedApplications` | 呼び出し元クライアントアプリを許可する。**空のままだと 403** |

Easy Auth の「リダイレクトか 401 か」は**未認証リクエストにのみ**適用されます。
有効なベアラートークンを付ければ、User-Agent がブラウザでなくても通ります。

```bash
# --resource ではなく --scope を使う（--resource は .default を要求するので管理者同意が必要）
TOKEN=$(az account get-access-token --scope "api://<appId>/access_as_user" --query accessToken -o tsv)
curl -s -X POST "https://$FQDN/mcp" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
```

検証済みの振る舞い:

| リクエスト | 結果 |
|---|---|
| ブラウザ UA、未認証 | 302（ログインへ） |
| curl / MCP、未認証 | 401 |
| curl / MCP、Bearer あり | 200 |

VS Code / Copilot からは `.vscode/mcp.json`（`deploy/mcp.json.example` からコピー）の
`nlweb-azure-cloud` を使います。URL を自分の FQDN に書き換えると、接続時にトークンを聞かれます。

<details>
<summary>スクリプトを使わず手動で設定する場合</summary>

```bash
FQDN=$(az containerapp show -n nlweb-azres -g $RG --query properties.configuration.ingress.fqdn -o tsv)
TENANT=$(az account show --query tenantId -o tsv)

APPID=$(az ad app create --display-name "nlweb-azres-auth" --sign-in-audience AzureADMyOrg \
  --query appId -o tsv)
az ad sp create --id $APPID
az ad app update --id $APPID \
  --web-redirect-uris "https://$FQDN/.auth/login/aad/callback" \
  --enable-id-token-issuance true
az ad app update --id $APPID --identifier-uris "api://$APPID"

SECRET=$(az ad app credential reset --id $APPID --append --years 1 --query password -o tsv)
az containerapp secret set -n nlweb-azres -g $RG \
  --secrets microsoft-provider-authentication-secret="$SECRET"
unset SECRET

az containerapp auth microsoft update -n nlweb-azres -g $RG \
  --client-id $APPID \
  --client-secret-name microsoft-provider-authentication-secret \
  --issuer "https://login.microsoftonline.com/$TENANT/v2.0" \
  --allowed-audiences "api://$APPID" --yes
az containerapp auth update -n nlweb-azres -g $RG \
  --unauthenticated-client-action RedirectToLoginPage \
  --redirect-provider azureactivedirectory
```

`access_as_user` スコープの公開、`requestedAccessTokenVersion: 2`、Azure CLI の事前承認、
`allowedApplications` は Graph / ARM の直接呼び出しが必要です（`setup-mcp-auth.sh` を参照）。
`--allowed-audiences` は**複数値を受け付けません**し、`az containerapp auth update --set` は
配列要素を引用符ごと文字列化するので使えません。

</details>

## セキュリティ

- **公開エンドポイントは必ず認証で保護してください。** このアプリは Azure リソースの一覧
  （名前・リソースグループ・リージョン・SKU・タグ・構成値）に加えて、
  **セキュリティ評価の未対応項目**と**変更履歴（変更者を含む）**も返します。
- エクスポート時、`key` / `password` / `secret` / `credential` / `token` /
  `connectionString` / `sas` / `certificate` などにマッチするプロパティ名は除外されます
  （`SECRET_KEY_PATTERN`）。
- `data/` 以下は実インベントリそのものです。`.gitignore` 済みですが、
  共有時は取り扱いに注意してください。変更履歴には変更者の UPN / プリンシパル ID が含まれます。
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

Easy Auth は**未認証**リクエストのとき、User-Agent を見てブラウザには 302
（ログインへリダイレクト）、curl や MCP クライアントには 401 を返します。

これは「非ブラウザは通さない」という意味ではありません。`Authorization: Bearer <token>` を
付ければ通ります。`deploy/setup-mcp-auth.sh` で設定してから、次でトークンを取得してください。

```bash
az account get-access-token --scope "api://<appId>/access_as_user" --query accessToken -o tsv
```

### ベアラートークンを付けても 403

トークン自体は受け入れられている（401 ではない）ので、検証ルール側の問題です。
トークンのクレームをデコードして確認してください。

| 症状 | 原因 |
|---|---|
| `iss` が `https://sts.windows.net/<tid>/` | v1 トークン。`api.requestedAccessTokenVersion` を `2` にする |
| `aud` が allowedAudiences にない | `api://<appId>` を allowedAudiences に追加 |
| 上記が合っていても 403 | `defaultAuthorizationPolicy.allowedApplications` が空。呼び出し元の appId を追加する |

`requestedAccessTokenVersion` を変えた直後は Azure CLI が**古い v1 トークンをキャッシュ**しています。
失効を待つか、`~/.azure/msal_token_cache.json` から対象トークンを除去してください。

### 埋め込みが途中で失敗する

`db_load` の埋め込みバッチは 60 秒でタイムアウトします。`--batch-size 25` を指定してください。

### ツールが選ばれず、いつも普通の検索になる

上流の NLWeb は `site=all` かつ `aggregation_enabled: false` のとき、ツール選択を丸ごと
スキップして `search` に直行します（`core/router.py`）。
`config_nlweb.yaml` の `tool_selection_for_all_sites: true` で解除できます。

同様に `tools.xml` / `prompts.xml` には `<Site id="all">` セクションがあり、
存在するとそちらが**優先されて default が読まれません**。
このリポジトリでは `tools.xml` 側を `id="all_federated"` にリネームして default に
フォールバックさせています。

## ライセンス

このリポジトリのコードは MIT License です。[NLWeb](https://github.com/nlweb-ai/NLWeb) も MIT License です。
