# 設計

## 1. 概要

このドキュメントは、[requirements_ja.md](requirements_ja.md) の要件を **どう実現するか** を規定
します。これらの選択の背景にあるプロダクト上の根拠は [vision_ja.md](vision_ja.md) が示します。

5 つの取り込み出力をローカルの Qdrant ストアに埋め込み、Azure 専用の 2 つのツールを追加した
NLWeb インスタンスがそれを提供します。

| サイト | アイテム型 | ソース | 答える質問 |
|---|---|---|---|
| `azure-resources` | `Service` | ARG `resources` + `resourcecontainers` | サブスクリプションに何が存在するか |
| `azure-advisor` | `Recommendation` | ARG `advisorresources` | 何を改善すべきか |
| `azure-security` | `Report` | ARG `securityresources` | セキュリティ上の未対応事項は何か |
| `azure-changes` | `Event` | ARG `resourcechanges` | 直近で何が、誰によって変わったか |
| `azure-portal-docs` | `TechArticle` | Microsoft Learn | ポータルをどう操作するか |

単なる検索を拡張する 2 つのツール:

- `azure_diagram` — 決定的な Mermaid 依存関係図。モデル呼び出しなし。
- `azure_action` — 検索で得た実在リソースに基づく Azure CLI コマンド。

*対応要件: R1–R3、R6–R8。*

## 2. アーキテクチャ

```mermaid
flowchart TB
    subgraph ingest["取り込み（ローカル、任意のタイミング）"]
        ARG[(Azure Resource Graph)]
        LRN[(Microsoft Learn)]
        EX1[azure_resources_to_schema.py]
        EX2[azure_insights_to_schema.py]
        EX3[learn_docs_to_schema.py]
        FILES[/"data/*.txt<br/>url TAB schema.org JSON"/]
        ARG --> EX1 --> FILES
        ARG --> EX2 --> FILES
        LRN --> EX3 --> FILES
    end

    subgraph index["インデックス化"]
        LOAD[db_load --delete-site --force-recompute --batch-size 25]
        Q[(Qdrant、ローカル、単一ライター)]
        FILES --> LOAD --> Q
    end

    subgraph serve["提供（NLWeb クローン + patch）"]
        ROUTER[ToolSelector]
        SEARCH[search]
        DIAG[azure_diagram]
        ACT[azure_action]
        Q --> SEARCH
        Q --> DIAG
        Q --> ACT
        ROUTER --> SEARCH
        ROUTER --> DIAG
        ROUTER --> ACT
    end

    AOAI[(Azure OpenAI<br/>chat + embedding、Entra ID)]
    AOAI -.-> LOAD
    AOAI -.-> ROUTER
    AOAI -.-> ACT

    UI[Web UI]
    REST["REST /ask"]
    MCP["MCP /mcp"]
    SEARCH --> UI & REST & MCP
    DIAG --> UI & REST & MCP
    ACT --> UI & REST & MCP
```

取り込みと提供はプレーンテキストファイルの契約で分離されています。そのためサーバーに触れずに
エクスポーターを書き換えたり追加したりでき、Azure に再問い合わせせずにサーバーを再ビルドできます。

*対応要件: R5、R9。*

## 3. リポジトリ構成

| パス | 責務 |
|---|---|
| `ingest/azure_resources_to_schema.py` | Resource Graph のインベントリ → Schema.org（マスキング付き） |
| `ingest/azure_insights_to_schema.py` | Advisor、セキュリティ評価、変更履歴 → Schema.org |
| `ingest/learn_docs_to_schema.py` | Microsoft Learn の目次 → Schema.org |
| `ingest/refresh.sh` | 5 サイト全体の再エクスポートと再読み込み |
| `deploy/Dockerfile` | Container Apps 用イメージ |
| `deploy/build.sh` | パッチ適用済みクローンからのイメージビルド（ACR またはローカル） |
| `deploy/nlweb-config.patch` | NLWeb クローンに適用するすべての変更 |
| `deploy/setup-mcp-auth.sh` | Entra ID サインインとベアラートークンの設定 |
| `deploy/env.example` | `nlweb/.env` のテンプレート |
| `deploy/mcp.json.example` | VS Code の MCP 登録テンプレート |
| `tests/` | エクスポーターの単体テストとドキュメント一式のチェック |
| `.github/workflows/ci.yml` | テストおよびスクリプト・テンプレートのチェックを実行 |

`nlweb/`（クローン）と `data/`（エクスポート出力）はバージョン管理対象外です。

## 4. 取り込み層

### 4.1 リソースインベントリ

認証はスコープ `https://management.azure.com/.default` に対する `DefaultAzureCredential` を使い、
キーは保存しません。クエリは
`https://management.azure.com/providers/Microsoft.ResourceGraph/resources?api-version=2022-10-01`
に POST します。

```kql
// RESOURCE_QUERY
resources
| project id, name, type, kind, location, resourceGroup, subscriptionId, sku, tags, properties, identity

// CONTAINER_QUERY（--include-containers のときのみ）
resourcecontainers
| project id, name, type, location, resourceGroup, subscriptionId, tags, properties
```

ページングは `options.$top = 1000` を使い、応答に `$skipToken` がある限り繰り返します。
`--subscription` が指定された場合はリクエストボディに `subscriptions` 配列を含め、指定が無い場合は
読み取り可能なすべてのサブスクリプションが対象になります。

呼び出しの流れ: `get_token` → `arg_query` → `to_schema_org`（内部で `service_names`、`portal_url`、
`build_description`、`flatten` を呼ぶ）→ 書き出し。

`SERVICE_NAMES` は 47 種のリソースタイプを `(日本語, 英語)` の組に対応付けます。両方が書き出され、
日本語名は `alternateName` とプロパティに、英語名は `serviceType` に入るため、どちらの言語の質問でも
アイテムが得られます（NFR-8）。

`portal_url` は `https://portal.azure.com/#@<tenantId>/resource<resourceId>/overview` を生成します。
これはアイテムの安定した同一性であると同時に、利用者がそのままクリックできるリンクにもなります。

*対応要件: R1。*

### 4.2 Advisor・セキュリティ・変更

| 種別 | テーブル | フィルター |
|---|---|---|
| advisor | `advisorresources` | `type =~ 'microsoft.advisor/recommendations'` |
| security | `securityresources` | `type =~ 'microsoft.security/assessments'`。`--include-healthy` が無ければ `tostring(properties.status.code) == 'Unhealthy'` を追加 |
| changes | `resourcechanges` | `changeTime > ago({days}d)`、降順、`limit {limit}` |

既定値は `--days 14`（Resource Graph が提供する保持期間）と `--limit 500` です。

リソースと異なり、複数の指摘が 1 つの対象リソースを共有しうるため、素朴なポータル URL は衝突し、
ローダーは最後のアイテムだけを残してしまいます。そこで `unique_portal_url` がアイテムごとの識別子を
クエリパラメーターとして付加します（`?nlweb=advisor-<name>`、`?nlweb=assessment-<name>`、
`?nlweb=change-<name>`）。加えて `write_site` は URL をキーとした `seen` 集合を保持し、重複をスキップ
します。

`describe_changes` はプロパティ差分を文章と構造化プロパティの両方で表現し、
`MAX_CHANGED_PROPERTIES = 15` を上限とし、変更前後の各値を 80 文字で切り詰めます。

二言語対応の変換表 `CATEGORY_JA`、`IMPACT_JA`、`SEVERITY_JA`、`CHANGE_TYPE_JA` が、各アイテムの名前と
プロパティに埋め込む日本語値を供給します。

*対応要件: R2、NFR-8。*

### 4.3 ドキュメント

`GET https://learn.microsoft.com/{locale}/{docset}/toc.json` を `collect_toc_entries` が再帰的に
走査します。`absolute_url` は各 `href` を正規化します。クエリ文字列とフラグメントを除去し、空の参照と
索引のみの参照を破棄し、絶対 URL はそのまま通し、ルート相対パスにはロケール接頭辞を付け、それ以外は
docset のベースに連結します。

記事は `--workers 8` の `ThreadPoolExecutor` でリクエストごとに 60 秒のタイムアウトを設けて取得し、
`nlweb-azure-docs-ingest/1.0` を名乗ります。1 記事の失敗はログに残してスキップするため、1 本のリンク
切れが実行全体を中断させることはありません。

抽出は DOM ではなく正規表現ベースで、エクスポーターを依存関係なしに保っています。`h1` は `name` と
`headline` になり、`h2` は `NOISE_HEADINGS` で除外したうえで `articleSection` になり、`description`、
`ms.topic`、`ms.date` は meta タグから読み取ります。description は
`MAX_DESCRIPTION_CHARS = 900` を上限とし、末尾にセクション見出しの要約を付けることで、埋め込みが
そのページの実際の内容を反映するようにしています。

この末尾要約と `isPartOf` のコレクション名は埋め込み対象のテキストの一部であるため、1 つの言語で
書き下すのではなく、`--locale` の言語部分をキーとする `LOCALIZATION` テーブルから選択します。
`en-us` の docset は英語で、`ja-jp` の docset は日本語で記述されます。コレクション名は docset の
末尾セグメントから導出し（`azure/azure-monitor` は `Azure Monitor` になります）、`--collection` で
上書きできます。したがって別の docset やロケールの取り込みは、コード変更ではなく引数の問題です。

*対応要件: R3。*

### 4.4 データ契約

すべてのエクスポーターは 1 アイテム 1 行で書き出します。

```
<url>\t<schema.org JSON>
```

これは `db_load` が読み取る形式であり、取り込みと提供の間にある唯一の結合点です。

| アイテム型 | サイト | 特徴的なフィールド |
|---|---|---|
| `Service` | `azure-resources` | `alternateName`、`serviceType`、`category`（リソースタイプ）、`areaServed`（リージョン） |
| `Recommendation` | `azure-advisor` | `headline`（問題）、`category`、`about`（対象リソース） |
| `Report` | `azure-security` | `headline`（評価の表示名）、`category`、`about` |
| `Event` | `azure-changes` | `startDate`、`category`、`about` |
| `TechArticle` | `azure-portal-docs` | `articleSection`、`inLanguage`、`isPartOf`、`publisher`、`genre`、`dateModified` |

すべての型が `@context`、`@type`、`@id`、`url`、`name`、`description`、および `PropertyValue` の配列
である `additionalProperty` を共有します。機械可読な事実は `additionalProperty` に置かれます。ARM
リソース識別子、リソースタイプ、リソースグループ、サブスクリプション、SKU、タグ、平坦化された
リソースプロパティです。5.4 節はこの配列が存在し機械可読であることに依存しています。

リソースのアイテムは `azureResourceId` を、インサイトのアイテムは `targetResourceId` と種別を示す
`findingType`（`AdvisorRecommendation`、`SecurityAssessment`、`ResourceChange`）を持ちます。

*対応要件: R5。*

### 4.5 マスキングとサイズ制御

| 定数 | 値 | 効果 |
|---|---|---|
| `SECRET_KEY_PATTERN` | `key\|password\|secret\|credential\|token\|connectionstring\|sas\|certificate\|thumbprint\|hash\|salt`（大文字小文字を区別しない） | 一致するプロパティ名は `flatten` で除外され、`describe_changes` でもスキップされる |
| `MAX_VALUE_CHARS` | 200 | 値ごとの切り詰め |
| `MAX_PROPERTY_ENTRIES` | 40 | アイテムあたりの平坦化プロパティ数の上限 |
| `MAX_ITEM_CHARS` | 6000 | 直列化したアイテムが収まるまで `additionalProperty` を末尾から削除 |
| `MIN_DESCRIPTION_CHARS` | 200 | 短縮時に description が下回らない下限 |
| `MAX_CHANGED_PROPERTIES` | 15 | 記述する変更差分の上限 |

縮小は、2 つの Azure エクスポーターが共有する `shrink_to_fit(item, keep)` が行います。
`additionalProperty` の先頭 `keep` 件はアイテムを識別する情報（ARM ID、種別、リソースグループ、
サブスクリプション、サービス名）であり、決して削除しません。削除されるのは末尾の可変長部分
（SKU、タグ、平坦化プロパティ、削減額、カテゴリ、変更差分）だけです。末尾をすべて削っても収まらない
場合は description を `MIN_DESCRIPTION_CHARS` まで短縮します。この時点では description が唯一残った
可変長フィールドだからです。これによりアイテムは必ず上限に収束し、超過したまま出力されることは
ありません。

マスキングは値ベースではなく名前ベースです。これは意図的な過剰除外です。`hash` という名前の無害な
プロパティを落とすほうが、接続文字列を埋め込んでコンテナーイメージに焼き込んでしまうより望ましい
ためです。

サイズ上限は安全性と同じくらい検索品質のために存在します。アイテムサイズがクエリあたりのトークン
消費を直接左右する理由は 10 節で説明します。

*対応要件: R4。*

## 5. 提供層

### 5.1 patch 戦略

NLWeb は fork ではなく、浅いクローンに `deploy/nlweb-config.patch` を適用する形で利用します。本
プロジェクトが変更するすべて、すなわち 2 つの新しいハンドラーファイル、6 つの設定ファイル、2 か所の
小さなソース変更が、1 つのレビュー可能な成果物にまとまります。上流の更新は、マージではなく再クローン
と再適用で済みます（NFR-7）。

patch はあわせて `requirements.txt` も修正します。上流の `code/python/requirements.txt` への参照は
`AskAgent/python/` への移動前のものです。また `.dockerignore` に `.venv/` を追加します。

### 5.2 サイトレジストリ

`config/sites.xml` は 5 つのサイトを `itemType` と、各サイトがどの質問に答えるかを述べた説明とともに
宣言します。NLWeb はこの説明をサイトのランキングに使うため、タイトルではなく能力を述べる文として
書いています。

`config/config_retrieval.yaml` は、本デプロイが資格情報を持たない上流の `nlweb_west` と `shopify`
エンドポイントを無効化します。

`config/config_llm.yaml` は `low` 層を `high` 層と同じ `gpt-4.1` に設定します。本デプロイが単一の
チャットモデルしか用意しないためです。

*対応要件: R5、NFR-3。*

### 5.3 ツールルーティング

Web UI は常に `site=all` を送るため、Azure ツールが UI から到達可能になるまでに、上流の 3 つの
振る舞いを変更する必要がありました。

**アグリゲーション。** `aggregation_enabled: true` のとき `site=all` はフェデレーション検索と解釈され、
サーバーは外部のどの NLWeb インスタンスが答えられるかを `/who` に問い合わせ、1 件も見つからないまま、
ローカルインデックスを一度も検索せずに終了します。`aggregation_enabled: false` にすると `site=all` は
「ローカルの全サイト」を意味するようになり、これが本システムで求める挙動です。

**`site=all` でのツール選択。** アグリゲーションを無効にすると、上流の `core/router.py` は
`site == "all"` のときつねに素の `search` ツールを強制します。patch は `core/config.py` の
`NLWebConfig` に `tool_selection_for_all_sites` フラグを追加し、
`AppConfig.is_tool_selection_for_all_sites_enabled()` で公開し、`ToolSelector` の短絡をそのフラグに
条件付けます。`config/config_nlweb.yaml` でこれを `true` にします。

**`site=all` でのプロンプト解決。** `config/tools.xml` には元々 `<Site id="all">` セクションがあり、
このセクションが存在すると優先されて `default` セクションが読まれません。patch はこれを
`all_federated` にリネームし、`site=all` が Azure ツールの定義されている `default` にフォールバック
するようにします。汎用の `details` と `compare` は `enabled="false"` にします。`prompts.xml` が
これらのプロンプトを `Site id="default"` の下にしか定義しておらず、`site=all` ではプロンプトが解決
できず空の回答を返すためです。

```mermaid
flowchart LR
    Q[クエリ, site=all] --> AGG{aggregation_enabled}
    AGG -->|true| WHO[フェデレーション /who] --> ZERO[候補 0 件、ローカル検索なし]
    AGG -->|false| FLAG{tool_selection_for_all_sites}
    FLAG -->|false| S[強制: search]
    FLAG -->|true| SEL[ツール選択]
    SEL --> S2[search]
    SEL --> D[azure_diagram]
    SEL --> A[azure_action]
```

ツール選択はスコアベースです。有効な各ツールがクエリに対して 0〜100 で採点され、最高点が選ばれます。
`azure_diagram` は可視化の意図（図、構成図、可視化、依存関係、つながり、アーキテクチャ、diagram、
topology）で高得点、単純な参照では低得点になります。`azure_action` は運用の意図（コマンド、CLI、
スクリプト、どうやって、手順、変更したい、止めたい、消したい、再起動）で高得点、検索・一覧や概念的な
質問では低得点になります。

*対応要件: R6、R7.1–R7.2、R8.1–R8.2。*

### 5.4 `azure_diagram`

`methods/azure_diagram.py` の `AzureDiagramHandler` として実装されています。言語モデルは呼び出しま
せん。辺は Azure 自身がリソースプロパティに埋め込んだ ARM リソース識別子から復元されるため、同じ
クエリは常に同じ図を、推論コストなしで生成します（NFR-4）。

| 定数 | 値 | 目的 |
|---|---|---|
| `RESOURCE_SITE` | `azure-resources` | 連結対象の ARM 識別子を含みうるのはインベントリのサイトのみ |
| `CANDIDATE_RESULTS` | 80 | 絞り込み前に取得し、最終的なノード集合の外でも辺を見つけられるようにする |
| `MAX_NODES` | 25 | 描画される図の可読性の上限 |
| `MAX_EDGES` | 60 | 辺の走査と描画の上限 |
| `MAX_LABEL_CHARS` | 34 | Mermaid ラベルの切り詰め |
| `SELF_ID_KEYS` | `azureResourceId`、`targetResourceId` | ノード自身を示すもので、辺の宛先ではない |
| `CONTAINER_TYPES` | サブスクリプション、リソースグループ | ノードではなくグループとして描画する |
| `ARM_ID_RE` | `/subscriptions/<uuid>/resourceGroups/<name>/providers/...` | プロパティ値の中の参照を検出する |

処理の流れ:

1. **検索** — `RESOURCE_SITE` から最大 `CANDIDATE_RESULTS` 件を取得する。
2. **`_build_nodes`** — 各アイテムの `additionalProperty` を辞書に変換し、`SELF_ID_KEYS` から自身の
   識別子を読み、重複と `CONTAINER_TYPES` をスキップし、小文字化したリソース識別子をキーとする。各
   ノードは Mermaid のキー（`n0`、`n1`、…）、表示名、種別（日本語のサービス名、無ければリソース
   タイプ）、グループ（リソースグループ、サブスクリプション直下なら代替表記）、およびプロパティ辞書
   全体を保持する。
3. **`_build_edges`** — 全ノードの全プロパティ値を `ARM_ID_RE` で走査し、ヒットを `_resolve` で解決
   する。自己辺と重複する組は除外し、走査は `MAX_EDGES` で打ち切る。辺のラベルは `_edge_label` が
   生成し、`properties.ipConfigurations[0].properties.subnet.id` のようなプロパティパスを `subnet` に
   縮約する。
4. **`_resolve`** — 小文字化した識別子の完全一致、それが無ければ前方一致。前方一致はちょうど 1 つの
   ノードに一致する場合のみ受け入れる。曖昧な前方一致は辺を生まず、再現率より正しさを優先する
   （R7.5）。
5. **`_trim`** — リソースグループごとの接続数を数え、最も多いものを焦点に選ぶ。次に
   `(焦点グループ外か, 未接続か)` でノードを順位付けし、上位 `MAX_NODES` 件を残す。削除されたノードを
   参照する辺は取り除く。
6. **`_render`** — `flowchart LR` を生成し、リソースグループごとに 1 つの `subgraph`、
   `name<br/>kind` のノードラベル、ラベル付きの辺を出力する。

```mermaid
flowchart LR
  subgraph g0["rg-nlweb-azres"]
    n0["nlweb-azres<br/>Container Apps"]
    n1["acrnlweb<br/>Container Registry"]
  end
  n0 -->|registry| n1
```

*対応要件: R7。*

### 5.5 `azure_action`

`methods/azure_action.py` の `AzureActionHandler` として実装されています。

| 定数 | 値 | 目的 |
|---|---|---|
| `MAX_CONTEXT_RESOURCES` | 8 | プロンプトのサイズを抑え、モデルの焦点を保つ |
| `LLM_TIMEOUT` | 30 | 秒 |
| `CONTEXT_FIELDS` | `resourceType`、`resourceGroup`、`subscriptionName`、`subscriptionId`、`location`、`sku.name`、`targetResourceType`、`targetResourceId` | CLI コマンドが実際に必要とするプロパティの部分集合 |

`do()` は意図を解決し（ツールの構造化出力から、無ければ文脈解決済みクエリから）、関連リソースを
検索し、`_context` でコンテキストを構築し、モデルを呼び出し、`_render` で描画し、検索で得た
リソースを出典として返します。

この設計の要点は根拠付けです。`_context` は検索で得た各アイテムを
`name=X | type=Y | rg=Z | sub=W` のような 1 行に縮約し、プロンプトはその一覧にある名前、リソース
グループ、サブスクリプションだけを使うようモデルを制約します。モデルは Azure のインベントリを
思い出すよう求められているのではなく、与えられたインベントリに対してコマンドを書くよう求められて
います。

プロンプトの拘束条件は次のとおりです。

- 与えられた一覧のリソースのみを使うこと
- 調査目的の意図なら読み取り専用コマンド（`show` / `list`）のみを返すこと
- 状態を変更する操作では、`what-if` や `--dry-run` などの事前確認手段があれば必ず併記すること
- 元に戻しにくい操作は破壊的として印付けすること
- 説明は日本語で書くこと
- コマンドは 5 個以内に絞ること

応答スキーマは `{explanation, commands: [{purpose, command, destructive}]}` です。`_render` はこれを
Markdown に変換し、破壊的なエントリには目に見える警告を添えます。

ハンドラーはコマンドを実行しません。生成と実行を分離することで、サービスに必要なのは Azure への
読み取りアクセスだけになり、インデックスされたデータに仕込まれたプロンプトインジェクションが変更を
引き起こすこともありません。せいぜい、利用者がレビューするテキストが表示されるだけです。

*対応要件: R8。*

## 6. デプロイ

`deploy/Dockerfile` は `python:3.12-slim` 上の単一ステージビルドです。
`AskAgent/python/requirements.txt` をインストールし、`config/`、`static/`、`AskAgent/` をコピーし、
`PYTHONUNBUFFERED=1`、`PYTHONDONTWRITEBYTECODE=1`、`NLWEB_LOGGING_PROFILE=production` を設定し、
ポート 8000 を公開し、`/app/AskAgent/python` から `python -m webserver.aiohttp_server` を実行します。

`AskAgent/` をまるごとコピーするため、約 4 MB の Qdrant ストアがイメージに焼き込まれます。したがって
クラウド側のインスタンスがデータを読み込むことはありません。新しいインベントリの公開は
`refresh.sh` → `deploy/build.sh` → `az containerapp update` です。ビルド時に
`/app/AskAgent/data/db/.lock` を削除します。ローカルで稼働中のサーバーから取り込まれたロック
ファイルが残っていると、コンテナーの起動を妨げるためです。

`deploy/build.sh` はパッチ適用済みクローンをビルドコンテキストとし、`ACR` が設定されていれば
`az acr build` を、そうでなければ `docker build` を実行します。ベクトルストアが存在しない・空である
場合と、稼働中のローカルサーバーがまだストアのロックを保持している場合はビルドを拒否します。
どちらもイメージを公開した後にしか症状が出ない失敗だからです。

**App Service ではなく Container Apps を選ぶ理由。** App Service の専用プランは F1 を含めて仮想
マシンのクォータを消費します。サンドボックス系のサブスクリプションでは割り当てが 0 であることが多く、
その場合どの SKU も作成できません。Container Apps はサーバーレスなので影響を受けません。

コンテナーアプリはシステム割り当てマネージド ID を使い、レジストリに対する `AcrPull` と Azure
OpenAI アカウントに対する `Cognitive Services OpenAI User` を保持します。
`AZURE_OPENAI_AUTH_METHOD=azure_ad` により `AZURE_OPENAI_API_KEY` はプレースホルダーのままとなり、
テナントポリシーで `disableLocalAuth: true` が強制される環境でも動作します。

*対応要件: R11、NFR-5。*

## 7. 認証

`deploy/setup-mcp-auth.sh` は、ブラウザサインインとプログラムからのベアラーアクセスの両方を担う
1 つのアプリケーション登録を構成します。冪等であり、`${APP}-auth` に一致する既存の登録があれば
再利用します。事前承認には Azure CLI の既知のクライアント識別子
`04b07795-8ddb-461a-bbee-02f9e1bf7b46` を使います。

| 設定 | 値 | 理由 |
|---|---|---|
| `signInAudience` | `AzureADMyOrg` | シングルテナント |
| `web.redirectUris` | `https://<fqdn>/.auth/login/aad/callback` | Easy Auth のコールバック |
| `web.implicitGrantSettings.enableIdTokenIssuance` | `true` | Easy Auth はハイブリッドフロー（`code+id_token`）を使う。これが無いとブラウザサインインが 401 になる |
| `identifierUris` | `api://<appId>` | クライアントがトークンを要求する対象オーディエンスを与える |
| `api.oauth2PermissionScopes` | `access_as_user` | クライアントが要求する委任スコープ |
| `api.requestedAccessTokenVersion` | `2` | 既定では v1 トークン（`iss: sts.windows.net/...`）が発行され、v2.0 issuer で検証する Easy Auth が 403 で拒否する |
| `api.preAuthorizedApplications` | Azure CLI → `access_as_user` | 開発者が管理者同意なしにトークンを取得できるようにする |
| `validation.allowedAudiences` | `api://<appId>`、`<appId>` | 両方の表記を受け入れる |
| `defaultAuthorizationPolicy.allowedApplications` | Azure CLI、`<appId>` | 空の一覧はすべての呼び出し元を 403 で拒否する |

スコープの作成、トークンバージョン、事前承認は Microsoft Graph の `PATCH` で設定します。オーディエンス
と許可アプリケーションの一覧は、ARM から `authConfigs/current`（`api-version=2024-03-01`）を読み、
JSON を編集して `PUT` で書き戻します。どちらも `az containerapp auth` だけでは到達できません。
`--allowed-audiences` は 1 つの値しか受け付けず、`az containerapp auth update --set` は配列要素を
引用符ごと文字列化してしまいます。

Easy Auth の「リダイレクトか 401 か」の判断は、*未認証* のリクエストにのみ適用されます。

| リクエスト | 結果 |
|---|---|
| ブラウザのユーザーエージェント、資格情報なし | 302（サインインへ） |
| curl または MCP クライアント、資格情報なし | 401 |
| 有効なベアラートークンを持つ任意のクライアント | 200 |

トークンは `az account get-access-token --scope "api://<appId>/access_as_user"` で取得します。
`--resource` ではなく `--scope` が必要です。`--resource` は `.default` スコープを要求し、管理者同意が
必要になるためです。

`deploy/mcp.json.example` は `nlweb-azure-local`（`http://localhost:8000/mcp`、認証なし）と
`nlweb-azure-cloud`（コンテナーアプリの URL、`Authorization: Bearer ${input:nlwebToken}`）を登録
します。`nlwebToken` は `password: true` の `promptString` 入力であり、トークンがリポジトリに保存
されることはありません。

*対応要件: R9.4–R9.5、R10。*

## 8. セキュリティ

インデックスされたコーパスは構造上機密です。リソース名、ARM 識別子、リージョン、SKU、タグ、構成値、
未対応のセキュリティ指摘、そして変更履歴には変更を行った人物のユーザープリンシパル名が含まれます。
ここから 3 つの制御が導かれます。

**エクスポート時のマスキング。** `SECRET_KEY_PATTERN`（4.5 節）が、ディスクへの書き出しや埋め込みの
前に資格情報らしいプロパティを除去します。

**成果物をバージョン管理外にすること。** `.gitignore` は `nlweb/`、`data/`、`*.txt.gz`、`.env`、
`.venv/`、`__pycache__/`、`*.pyc`、`.vscode/` を除外します。ベクトルストアはコンテナーイメージに
焼き込まれる（6 節）ため、イメージ自体も `data/` と同じ機密性を引き継ぎます。

**認証された公開。** 公開エンドポイントは Easy Auth（7 節）で保護します。エンドポイントが何を返すかを
考えれば、これは推奨ではなく要件です。

さらに 2 つの性質が影響範囲を限定します。Azure へのクエリはすべて読み取り専用であり、`azure_action`
は実行せずテキストを返すため、インデックスされた内容が変更を引き起こすことはありません。

*対応要件: R4、R10、NFR-5、NFR-6。*

## 9. 運用

`ingest/refresh.sh` は `set -euo pipefail` の下で動作するため、いずれかの手順が失敗すると、部分的に
再読み込みされたインデックスを残さずに中断します。

```mermaid
flowchart TB
    G{"pgrep app-aiohttp.py"} -->|検出| STOP["exit 1: 先にサーバーを停止"]
    G -->|未検出| V[nlweb/.venv を有効化]
    V --> E1[リソースをエクスポート --include-containers]
    E1 --> E2[インサイトをエクスポート --days CHANGE_DAYS]
    E2 --> E3[ドキュメントをエクスポート --locale DOCS_LOCALE]
    E3 --> L["db_load を 5 回<br/>--delete-site --force-recompute --batch-size 25"]
    L --> R[再読み込みしたサイトを報告]
```

このガードは、ローカルの Qdrant ストアが単一ライターしか許さないために存在します。サーバーが動作中
だと `db_load` はロックで失敗します。スクリプトは動作中のプロセスを検出し、後で分かりにくく失敗する
代わりに `pkill` コマンドを表示します。

| 変数 | 既定値 |
|---|---|
| `NLWEB_RESOURCE_SITE` | `azure-resources` |
| `NLWEB_DOCS_SITE` | `azure-portal-docs` |
| `NLWEB_DOCS_LOCALE` | `ja-jp` |
| `NLWEB_CHANGE_DAYS` | `14` |

毎回の読み込みで `--delete-site` を付けることが、インデックスの正確さを保ちます。サイトはマージでは
なく作り直されるため、Azure 上で削除されたリソースはインデックスからも消えます。

実行時の構成は `nlweb/.env` にあり、`deploy/env.example` がテンプレートです。
`AZURE_OPENAI_ENDPOINT`、`AZURE_OPENAI_AUTH_METHOD=azure_ad`、
`AZURE_OPENAI_API_KEY=unused-azure-ad-auth`、`NLWEB_LOGGING_PROFILE`、`NLWEB_APPSDK_BASE_URL` を
含みます。

`QDRANT_URL` と `QDRANT_API_KEY` はテンプレートに記載していますが、コメントアウトしてあります。
これらを設定すると NLWeb は Qdrant サーバーを参照するようになり、本設計が前提とするファイルベースの
ストアと矛盾します。イメージには空のインデックスが焼き込まれる一方、`refresh.sh` はコンテナーが
決して読まない先に書き込むことになるためです。既定値ではなく、代替構成の記録として残しています。

*対応要件: R12、R5.3。*

## 10. 制約とトレードオフ

**埋め込みのバッチサイズ。** `db_load` は `--batch-size 25` で呼び出す必要があります。既定の 100 は
埋め込みリクエストの 60 秒タイムアウトを超え、読み込みが途中で失敗します（NFR-2）。

**ランキングのコストと容量。** NLWeb は候補アイテム 1 件につき 1 回のモデル呼び出しを、およそ 50 並列
で、各プロンプトにアイテムの JSON 全体を含めて発行します。1 クエリあたり 75K トークン程度になります。
容量の小さいデプロイではこれらの呼び出しが `core/llm.py` の既定 8 秒タイムアウトを超え、症状は同一
クエリでも結果件数がぶれることとして現れます。対処はチャットデプロイの容量を上げるか、
`MAX_ITEM_CHARS` を下げることです。これが 4.5 節のサイズ上限とクエリの挙動を直接つなぐ点です
（NFR-1）。

**モデル互換性。** NLWeb は `temperature=0.7` と `max_tokens` を送ります。GPT-5 系のモデルは両方を
拒否し、`max_completion_tokens` を要求し、`temperature` は 1 しか受け付けません。サポートされる
選択肢は `gpt-4.1` と `gpt-4.1-mini` です（NFR-3）。

**変更履歴の保持期間。** 14 日は本システムではなく Azure Resource Graph の `resourcechanges` テーブル
側の仕様です。

**決定的なツールと生成的なツール。** `azure_diagram` は決定的で無償ですが、Azure がすでに ARM 識別子
としてリソースプロパティに符号化した関係しか描けません。名前や慣習で表現された関係は見えません。
`azure_action` は生成的で任意の意図を表現できますが、根拠付けは検索の品質に依存します。両者を分ける
ことで、それぞれが予測可能な形で失敗するようにしており、これが [vision_ja.md](vision_ja.md) の
原則 P2 の実現方法です。

**図における前方一致。** `_resolve` は、ちょうど 1 つのノードに一致する場合にのみ短縮された識別子を
受け入れます。曖昧な参照は黙って辺を生みません。辺が欠けることは、誤った辺があることより小さな欠陥
だと判断したためです。

## 11. 検証

エクスポーターは辞書を入力とする素の関数であるため、Azure に対してではなく直接その振る舞いを
検証します。`tests/test_ingest.py` は 3 つのスクリプトを import し（`get_token` が Azure SDK を遅延
import するため、資格情報も依存パッケージもなくモジュールを読み込めます）、R1〜R4 が定めるマスキング、
サイズ制御、ポータル URL の一意性、日英ラベル、目次解決の各規則を検証します。

`tests/test_docs.py` はドキュメント一式自体を検証します。`docs/` 配下のすべての文書に
`docs/l10n/<name>_ja.md` の対訳が存在すること、両者の見出しレベルの並びが一致すること、
相対 Markdown リンクがすべて解決することを確認します。これらは従来手作業のチェックでした。

`.github/workflows/ci.yml` は両モジュールを `python -m unittest` で実行し、すべてのシェルスクリプトを
`bash -n` で構文検査し、スクリプトが実行可能であることと JSON テンプレートが妥当であることを確認し、
さらに `deploy/nlweb-config.patch` が上流の NLWeb に適用できなくなった場合はビルドを失敗させずに
報告します。これは NFR-7 が依拠する保守シグナルです。

## 12. 要件トレーサビリティ

| 設計セクション | 要件 |
|---|---|
| 2. アーキテクチャ | R5、R9 |
| 4.1 リソースインベントリ | R1 |
| 4.2 Advisor・セキュリティ・変更 | R2、NFR-8 |
| 4.3 ドキュメント | R3 |
| 4.4 データ契約 | R5 |
| 4.5 マスキングとサイズ制御 | R4 |
| 5.1 patch 戦略 | NFR-7 |
| 5.2 サイトレジストリ | R5、NFR-3 |
| 5.3 ツールルーティング | R6、R7.1–R7.2、R8.1–R8.2 |
| 5.4 `azure_diagram` | R7、NFR-4 |
| 5.5 `azure_action` | R8 |
| 6. デプロイ | R11、NFR-5 |
| 7. 認証 | R9.4–R9.5、R10 |
| 8. セキュリティ | R4、R10、NFR-5、NFR-6 |
| 9. 運用 | R5.3、R12 |
| 10. 制約とトレードオフ | NFR-1、NFR-2、NFR-3、NFR-4 |
| 11. 検証 | R1〜R4、NFR-7、NFR-8 |
