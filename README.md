# 5サイト常時監視（site-monitor）

5つの公開サイトと共通の事前登録APIを、GitHub Actionsで定期的に外から確認する仕組みです。
問題が続くとワークフローが失敗し、GitHubの ci-failed 通知（ブランチ main）で担当側がすぐ気づけます。
秘密情報は使わず、フォーム送信やデータ書き込みもしません（事前登録APIはヘルスチェックのGETだけ）。

- 置き場所（ローカル）: /workspace/monitoring/repo
- 予定リポジトリ: Margin718/site-monitor（公開リポジトリ、ブランチ main）。2026-12-31 22時台 JST 時点では未作成・未公開（GitHubコネクタにリポジトリ作成機能がなく、このパソコンの git / gh にもログインがないため）
- 対象: supportstackpricing.com / globalhiringcost.com / marginpayout.com / opsstackpricing.com / creatorstackpricing.com / waitlist.supportstackpricing.com

## 監視内容と頻度

### uptime-monitor（15分ごと、workflow: .github/workflows/uptime.yml）

| 対象 | 確認内容 |
|---|---|
| 各サイトのトップ | HTTP 200、想定テキスト（サイト名・事前登録APIの参照・メール入力欄）、HTMLであること、最小サイズ、セキュリティヘッダー（X-Content-Type-Options、CSP frame-ancestors） |
| 主要ツール | Support: ai-resolution-calculator, switching-savings-calculator / GlobalHiringCost: employer-cost-calculator / MarginPayout: etsy-fee-calculator, ebay-fee-calculator / Ops: stack-builder, demo / Creator: switching-savings-calculator |
| 有料アプリ | support・globalhiringcost・ops・creator の /workspace/、marginpayout の /ledger。想定テキスト、Stripe購入リンクの存在、CSP frame-ancestors 'self' と X-Frame-Options SAMEORIGIN、ページが読むCSS/JSが200で返ること |
| 事前登録API | GET https://waitlist.supportstackpricing.com/api/waitlist/health が 200 で {"ok":true,"db":true} |
| サイトマップ | 4サイトの sitemap-index.xml と marginpayout.com/sitemap.xml が200で正しいXML |
| TLS/DNS | 7ホスト（5ドメイン + www.supportstackpricing.com + waitlist）の名前解決、証明書の有効性と期限（残り14日未満で警告、5日未満で失敗） |
| 応答時間 | 4秒超で警告、15秒超で失敗 |

誤報対策: 1回の実行の中で、問題があった対象だけ20秒おきに最大3回確認し、3回とも失敗したときだけ実行を失敗にします。途中で回復した場合は「recovered on retry」と記録します。

### daily-deep-check（毎日 07:23 JST、workflow: .github/workflows/daily.yml）

- サイトマップに載っている全URL（約1,100ページ）が200で返るか
- robots.txt が全拒否になっていないか、Sitemap行があるか
- サイト内リンク切れ（Cloudflareのメール保護用 /cdn-cgi/ は対象外）
- 外部リンク（アフィリエイト、公式料金、Stripe購入リンク、出典）約180件。utm_* だけが違うURLは1件にまとめる。同じホストへは1.5秒以上あけてアクセス
  - 404/410 など明確なリンク切れ → 失敗（ブラウザ相当のUser-Agentで失敗した場合は監視用User-Agentでも再確認し、そちらで成功すれば正常扱い）
  - 401/403/429 などのボット拒否、接続エラー・TLSエラー・5xx → 「確認できず」として警告のみ（データセンターからのアクセスを拒否するサイトが多いため）
  - 既知の問題として登録済みのURL（Papaya Global の料金URL）は、失敗しても警告として表示するだけで実行は失敗にしない。なお外部リンク確認はブラウザ相当のUser-Agentで行うため、この URL は現在 200 を返す（監視用User-Agentだと404）
- ページ内リンク（#アンカー）の飛び先がないもの → 警告のみ
- ドメインの有効期限（RDAP。残り45日未満で警告、14日未満で失敗）

## 通知の読み方

- 失敗すると実行ページの Summary に、壊れた対象・URL・理由の一覧と全チェックの表が出ます。ログには ::error 注記も出ます。
- 同じ内容が成果物（artifact）uptime-report-<run_id> / daily-report-<run_id> の JSON と Markdown に保存されます（uptimeは14日、dailyは60日）。
- JSON の failures 配列に {"id", "url", "problems"} が入ります。

## 失敗経路のテスト

uptime-monitor を手動実行（workflow_dispatch）するとき、simulate_failure を true にすると、到達できないテスト用URLを1件追加します。
この実行だけが失敗し、main の設定は変わりません。次回の定期実行は通常どおりです。

ローカル:
    cd /workspace/monitoring/repo
    python3 monitor.py uptime
    python3 monitor.py uptime --simulate-failure
    python3 monitor.py daily
    python3 -m unittest discover -s tests -v

## 制限

- GitHub の schedule は混雑時に数分〜数十分遅れることがあり、15分ちょうどには動きません。
- 公開リポジトリでも、60日間リポジトリに動きがないと schedule が自動停止されます。
- GitHub 側の障害中は監視も止まります。
- サーバー側から取得する確認なので、ブラウザ上のJavaScriptの動作（計算結果、購入ボタンの動作）までは見ていません。
- Stripe の決済状況・Webhook は公開情報では確認できません。Stripeコネクタでの読み取り確認は別に行います。
- 外部サイトのボット拒否により、一部の外部リンクは「確認できず」になります。

## 公開後の確認手順（未実施）

1. 公開リポジトリ Margin718/site-monitor（main）へ、このフォルダのファイルを push する。
2. Actions で uptime-monitor と daily-deep-check を手動実行（workflow_dispatch）し、通常実行が成功することを確認する。
3. uptime-monitor を simulate_failure = true で手動実行し、失敗（終了コード1）になることを確認する。
4. keepalive を一度手動実行し、.github/keepalive.txt が main にコミットされることを確認する。

## 定期実行の維持（keepalive）

workflow: .github/workflows/keepalive.yml（毎月1日 12:17 JST、手動実行も可）。
.github/keepalive.txt にUTCの時刻を書いて main へコミットする。公開リポジトリは60日間動きがないと schedule が止まるため、その防止用。
このワークフローだけ contents: write 権限を持つ。リポジトリ設定で Actions の書き込みが禁止されていると push に失敗するので、その場合は Settings → Actions → General の Workflow permissions を確認する。

## 2026-12-31 のローカル確認

- 単体テスト 7件すべて成功。
- uptime: 31/31 OK、終了コード 0（22:00 JST）。
- uptime --simulate-failure: simulated-failure のみ失敗、終了コード 1。
- daily: 終了コード 0、警告3件（欠けた #アンカー 87件、外部リンク29件がボット拒否などで確認できず、marginpayout.com のドメイン期限照会が RDAP タイムアウト）。警告は実行を失敗にしない。
- リポジトリに入れるファイルに秘密情報・個人情報は含まれていない。__pycache__ とローカルのレポートはリポジトリ用フォルダから除いた。

## browser-check（毎日 08:11 JST、workflow: .github/workflows/browser.yml）

ヘッドレス Chromium（Playwright）で、計算機が実際に正しい結果を出すか、購入ボタンが有効な Stripe Payment Link につながっているかを確認します。設定は browser_targets.json、本体は browser_check.py。

### 計算機（7ページ、16シナリオ）

各ページを開き、初期表示の結果を期待値と比べます。さらに入力を1つ変えて再計算させ、変わった後の結果も比べます（JavaScriptが動かず初期表示のまま、という故障も見つけるため）。

| サイト | ページ | 見る値 |
|---|---|---|
| MarginPayout | etsy-fee-calculator | 利益・手取り・手数料合計（初期値、$50に変更） |
| MarginPayout | ebay-fee-calculator | 利益・手取り・手数料合計（初期値、$100に変更） |
| GlobalHiringCost | employer-cost-calculator | 法定費用・福利厚生・年間合計・月額・倍率（ドイツ、米国、$60,000×3人） |
| SupportStackPricing | ai-resolution-calculator | 比較表の上位行と行数（5席、10席） |
| SupportStackPricing | switching-savings-calculator | 現在・代替・差額（10席、20席） |
| OpsStackPricing | stack-builder | 月額合計・年額合計・節約額（10席、20席） |
| CreatorStackPricing | switching-savings-calculator | 最安プランと表の1行目（10,000人、20,000人）、同ページの収益プランナー |

期待値は 2027-01-01 の公開サイトから取り、Etsy・eBay は手数料の式で手計算して一致を確認しています。料金や手数料を意図して変えたときは browser_targets.json の期待値も更新してください。

### 購入ボタン（5ページ、10ボタン）

- ボタンが存在し、表示されていて、想定の https://buy.stripe.com/... にリンクし、ボタンの文字に想定価格（$12/mo など）があること
- ページに想定外の Stripe リンクが増えていないこと
- Payment Link が Stripe 側に存在すること。チェックアウト画面自身が呼ぶ公開エンドポイント merchant-ui-api.stripe.com/payment-links/<id> を使い、生きているリンクは plink_ ID を返し、無いリンクは 404 になります

注意: Payment Link のページを開くと（通常の HTTP GET/HEAD でも、ブラウザでも）、Stripe に本物の Checkout Session が1件作られます。これは24時間後に未払いで期限切れになり、「放棄されたチェックアウト」として売上データに混ざります。そのため定期実行では Payment Link を開きません。手動実行で render_checkout を true にすると、各リンクをブラウザで開いて商品名・USD金額・カード入力欄まで確認しますが、その分セッションが作られます。

merchant-ui-api は Stripe の公開ドキュメントにある API ではないため、仕様が変わると確認できなくなる可能性があります。その場合は「確認できず」ではなく失敗として出るので、Stripe コネクタで Payment Link の active を確認して切り分けてください。

### 誤報対策

各チェックは失敗したときだけ20秒おきに最大3回やり直し、3回とも失敗したときだけ実行を失敗にします。失敗すると Summary と ::error に、チェック名・シナリオ・期待値・実際の表示が出ます。レポートは artifact browser-report-<run_id>（60日）。

手動実行の simulate_failure を true にすると、わざと期待値を間違えた計算機チェックを1件足し、その実行だけ失敗します。

ローカル:
    pip install playwright==1.66.1 && python3 -m playwright install chromium
    python3 browser_check.py --out reports
    python3 browser_check.py --simulate-failure --out reports
