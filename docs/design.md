# 設計

## 目的と範囲

発表資料の「AIエージェント」（医療情報を扱うための要件の過不足を確認し、要望とあわせて検証案を整理する）と、「① AIエージェントによる検証案の整理」「③ 確認結果の提示、残っている課題の認識」を担う。試験の実行・観測・判定は麦漆が担い、このリポジトリでは行わない。

本人の要望（2026年11月5日）：①さまざまな医療情報系のガイドラインや品質保証の規格に則っているかをスキャンできるAI、②対話によってテスト範囲を決め、検証とテスト結果を提示できるAI。対象文書は「国内の公開ガイドライン」「医療機器ソフトウェアの規制」「セキュリティの公開基準」から始める（本人の選択）。

## 責務の分担

| 処理 | 担当 | 確かなこと |
| --- | --- | --- |
| 文書の取り込み | このリポジトリ | 取得先・取得日・SHA-256・ページ。版の名称は人が記入 |
| 断片の検索 | このリポジトリ（決定的） | 文字の2-gramと語の重なり。外部の呼び出しなし |
| 照合の候補 | AI（OpenAI） | 引用はそのリクエストで渡した断片だけ（サーバーが検証）。内容の妥当性は人が確認 |
| 候補に対応する主体 | AI（推定） | 値は一覧の4種だけ（サーバーが検証）。医療機関の対応が要るかどうかは、主体から決まった規則で付ける。実際の分担は人が確認 |
| 注意の観点の断片の選択 | このリポジトリ（決定的） | 観点ごとに、一覧で決めた出典から、観点の語で探して渡す。確かめたかどうかを観点ごとに返す |
| 注意の候補 | AI | その観点の出典の断片を引用した注意だけ（サーバーが検証）。該当するかどうかと法令の解釈は人が確認 |
| 試験範囲の下書き | AI | 観測の種類は麦漆の一覧だけ（サーバーが検証）。判定条件への対応づけは空 |
| 試験の実行・判定・部分ごとの状態 | 麦漆 | 実行記録と照合した結果 |
| 結果の説明 | AI | 状態と判定は麦漆の値を写す。AIは文だけ |

## HTTP API

認証は共有トークン（`X-Mugiurushi-AI-Token`、16文字以上）。既定は `127.0.0.1` で待ち受ける。入力は1MiBまで。モデルが未設定なら照合・対話は503。AIの応答がサーバーの検証を通らなければ502で、部分的な結果を返さない。

| 経路 | 入力 | 出力 |
| --- | --- | --- |
| `GET /v1/health` | — | モデルの設定状況、取り込み済みの文書 |
| `GET /v1/sources` | — | 文書の一覧と取り込みの記録 |
| `POST /v1/scan` | `system.summary`、`system.excerpts[{ref,text}]`、`operation`（導入先の医療機関の運用の説明。任意）、`source_ids`、`max_passages`、`answers[{question,answer}]`（ヒアリングの回答） | `findings[{status:"candidate", requirement, relevance, citations[{passage_id, source_id, document_id, source, document, version, page, origin, sha256, fetched_at, excerpt}], system_refs, verification{method, method_label, support, support_label, executable_check, how}, unknowns, patient_data, priority, responsible, responsible_label, operator_confirmation, operator_confirmation_note}]`、`responsibility`（主体ごとの件数）、`operation_described`、`questions[{id,text,why,options,audience,audience_label}]`（ヒアリングの質問）、`alerts[{status:"alert_candidate", topic, topic_label, concern, basis, citations, system_refs, unknowns, confirm}]`、`alert_screen{limits, topics[{topic, status, status_label, passages_used, alerts, sources}]}`、`priority_rule`、`not_covered`、`passages[{id, document_id, page, alert_topics}]`、`limits` |
| `POST /v1/ask` | `question`、任意の `system` | 断片だけを根拠にした `answer`、`citations`（出典の形は scan と同じ）、`grounded`（根拠の断片があったか） |
| `POST /v1/plan` | `system`、`findings[{id,requirement,how}]`、`answers` | 試験の案 `tests[{id,name,kind,finding_ids,steps,pass,observation}]`、`not_planned[{finding_id,reason}]`。同じ候補を二つの試験に入れない。観測の種類は判定に使える種類だけ。案は人が了承するまで実行されない |
| `POST /v1/dialogue/turn` | `system`、`concern`、`messages`、`current_aspects` | `reply`、`questions`、`aspects[{aspect{id,text,origin,observation,trial_checks:[]}, support, rationale, unknowns}]`、`out_of_scope`、`status:"draft"` |
| `POST /v1/results/explain` | 麦漆の `check_text`・`verdict`・`verification_passed`・`coverage` | 麦漆の判定と状態をそのまま、部分ごとの `explanation`、`next_steps` |

`aspects[].aspect` は麦漆の `set_aspects` にそのまま渡せる形にした。観測の種類の一覧は麦漆の `src/coverage.rs`（main `e3a4201`）から写した（`src/mugiurushi_ai/kinds.py`）。

`sources` は、指定した出典（指定がなければ一覧のすべて）ごとの状態をサーバーが返す：`not_in_catalog`（一覧にない）・`not_ingested`（取り込まれていない）・`not_selected`（取り込み済みだが、モデルに渡していない。`matched_passages` が1以上なら渡す件数に選ばれなかった（出典ごとに最上位の1件を先に選び、残りを全体の順位で埋める。出典の数が `max_passages`（既定20）より多い場合に起きる）、0なら説明と語が重なる断片が無かった。どちらも、その出典に該当する要求が無いことは示さない）・`used`（断片をモデルに渡した）。モデルの `not_covered` には任せない。

優先度（`priority`）はモデルに決めさせず、決まった規則で付ける：該当の見込みが `likely` で患者の情報に関わる（`patient_data`）要求は `high`、どちらか一方なら `medium`、どちらでもなければ `low`。

### 対応する主体（開発者と医療機関）

照合の候補には、その要求に対応する主体（`responsible`）を付ける。取り込んだ文書には、システムを作る側への要求と、システムを使う医療機関への要求（規程・体制・教育・委託先の管理など）が混ざっているため、開発者が導入先の医療機関に確認する事項を分けて読めるようにする。

| `responsible` | 意味 | `operator_confirmation` |
| --- | --- | --- |
| `developer` | 開発者・提供事業者が、システムの実装や設定で対応する | `false` |
| `operator` | システムを使う医療機関が、規程・体制・教育・契約などの運用で対応する | `true` |
| `shared` | 両方の対応が要る | `true` |
| `unclear` | 断片と説明から決められない | `false` |

- 主体はAIの推定で、一覧にない値を含む応答は返さない（502）。契約や体制による実際の分担は人が確認する。
- `operator_confirmation` はモデルに決めさせず、`responsible` から上の表の規則で付ける。麦漆の試験はシステムの動きだけを観測するため、`true` の候補は、確認の方法が麦漆で判定できる種類（`executable_check` が真）でも、医療機関が対応する部分が未確認のまま残る。
- `operation` は、導入先の医療機関の運用について開発者が聞き取って書いた説明。断片の検索とモデルへの資料に使う。受け取っていないときは `operation_described` が `false` になり、`limits` にその旨が入る。医療機関が自分で入力する画面や、回答の保存は持たない。
- `questions[].audience` は、開発者が答えられる質問（`developer`）か、導入先の医療機関に尋ねる質問（`operator`）か。

### 注意の候補（医行為・医療機器への該当）

要求の候補とは別に、システムの機能そのものが法令上の論点に当たりうる場合の注意を返す。観点は `src/mugiurushi_ai/alerts.py` の `TOPICS` で決める。

| 観点 | 見るもの | 根拠にする出典（`corpus/catalog.json` の `alert_topics`） |
| --- | --- | --- |
| `medical_practice` | 医師でない者やプログラムが、利用者の個別の状態に基づいて疾患名の提示・診断・治療方針の伝達・医薬品の使用の指示などを行う機能や表示 | オンライン診療の適切な実施に関する指針とQ&A、AIと医師法第17条の通知 |
| `medical_device` | 疾病の診断・治療・予防に使うことを目的とする機能や、そのように受け取れる表示 | プログラムの医療機器該当性に関するガイドライン |

- 観点ごとに、その観点の出典から最大6件の断片を、照合の件数（`max_passages`）とは別に渡す。検索にはシステムの説明に観点の語（出典の文書で使われている語）を加えるため、説明に医療の語が無くても観点の断片が渡る。目次の断片（点線が文字の3割以上）は除く。
- 注意は、その観点の出典の断片を1件以上引用したものだけを返す。一覧にない観点、断片を渡していない観点、渡していない断片の引用、ほかの出典だけを引用した注意を含む応答は返さない（502）。
- `alert_screen.topics[]` で、観点ごとに確かめたか（`screened`）・確かめていないか（`not_screened`。出典が一覧にない・取り込まれていない・`source_ids` の指定に入っていない）をサーバーが返す。
- 注意は「当たりうる」という候補で、違反・適法の判断ではない。指示文で、違反している・違法である・適法である・問題ない、と書かないよう求めている（文の内容はサーバーでは検査していない）。注意が無いことは、該当しないことを示さない。
- AIは注意を返すだけで、麦漆の流れを止めるかどうかは決めない。

取り込みは文書ごとに、取得記録（取得先・取得日・SHA-256）と断片を一つのファイル（`corpus/data/<文書ID>/snapshot.json`）にまとめ、一時ファイルから置き換える。照合は一度に読んだスナップショットから断片と取得記録を取るため、照合と同時に新版を取り込んでも、旧版の本文に新版のSHA-256を付けない。取り込みに失敗した場合は、以前の有効な版が残る。

`verification.support` は、その確認の方法を麦漆がどこまで扱えるか（`judged` 判定できる・`recorded_only` 記録のみ・`inference` 推定・`unsupported` 麦漆では観測できない・`human` 人による確認）。`executable_check` は `judged` のときだけ真で、それ以外の候補は試験が通っても未確認のまま残る。各応答の `model_call` には、指定したモデル名・APIが返したモデル名・応答のID・トークン数を記録する。

## 送るデータ

- OpenAIへ送るのは、公開文書の断片、開発者が書いたシステムの説明・コードの抜粋、麦漆の結果のうち確認項目の文と部分ごとの状態・説明だけ。
- 接続の試験とデモは架空のデータだけで行う。実患者の情報・生のログ・認証情報は送らない。麦漆から呼ぶときも、実行記録の生ログや画面写真、試験用の認証情報は送らない。
- 応答は `store=False` で送る。これは Responses の応答を OpenAI 側に保存させない設定で、不正利用の監視のためのログなど、ほかの保存を止めるものではない（[OpenAIのデータの扱い](https://developers.openai.com/api/docs/guides/your-data)）。
- モデルの接続先・APIキー・共有トークンは運営者がサーバー側で設定する。麦漆の画面から入力させない。

## 麦漆への組み込み

麦漆の main に組み込み済み（main `ad4148c` のコードで確認）。麦漆はサーバー側の設定でこのサービスを呼ぶ。送る前に内容と SHA-256 を返し、人が架空のデータだけであることを確かめて同じ SHA-256 を添えたときだけ送る（麦漆の `src/agent.rs`）。

| 麦漆の関数（`src/agent.rs`） | 呼ぶ経路 | 使い方 |
| --- | --- | --- |
| `scan`・`flow_scan` | `/v1/scan` | 照合の候補とヒアリングの質問を示す。`/flow` の「照合とヒアリング」 |
| `plan` | `/v1/plan` | 試験の案を示す。人が了承した案を確認項目として登録する。`/flow` の「試験の案」 |
| `ask` | `/v1/ask` | 断片を根拠にした回答を示す |
| `propose` | `/v1/dialogue/turn` | 対話の案を「確かめたい部分」の下書きとして示す。人が観測の種類と判定条件を選ぶまで未確認 |
| `explain` | `/v1/results/explain` | 麦漆の状態の横に説明を示す |

`/v1/scan` に加えた項目（`operation`、`findings[].responsible` と `operator_confirmation`、`questions[].audience`、`alerts`、`alert_screen`）は、麦漆 main `ad4148c` では使われない。麦漆の `scan_result` は応答から決まった項目だけを取り出すため、既存の表示は変わらず、加えた項目は麦漆側で受け取りと表示を足すまで画面に出ない。麦漆は `operation` も送らない。

試験の案から、試験の設定（起動・操作・判定条件）は作らない。設定と、確かめる項目と判定条件の対応づけは、人が麦漆の設定画面で入力する。

実際のモデル（`gpt-6.1-terra`）で画面から通した記録は、麦漆の次の文書にある。

- 対話（`/v1/dialogue/turn`）と結果の説明（`/v1/results/explain`）：`docs/validation-agent-live-2026-11-06.md`
- `/flow` の照合（`/v1/scan`）と試験の案（`/v1/plan`）：`docs/validation-flow-live-2026-11-06.md`、`docs/validation-clinic-demo-2026-11-07.md`

## 未実装・未確認

- 回答の品質の評価。候補の当たり外れを体系的に測っていない。対応する主体の推定と、注意の候補の見落とし・出しすぎも測っていない。実際のモデル（`gpt-6.1-terra`）では、架空の説明で形と検証を確かめただけ（2026-11-10。症状から病名を示す架空のアプリで注意2件、記録を保存するだけの架空の電子カルテで注意0件）。
- 注意の候補の文に断定（違反している・問題ない など）が無いことは、指示文に頼っている。サーバーでは検査していない。
- 注意の観点は医行為・医業と、プログラムの医療機器への該当の2つだけ。医療広告、薬剤師法、保健師助産師看護師法などは扱っていない。法令の条文そのもの（e-Gov 法令検索）は取り込んでいない（取り込みは PDF・Markdown・テキストだけ）。
- 試験の案（`/v1/plan`）は、医療機関の対応が要る候補を区別しない。
- 照合の断片の検索（説明との重なりで選ぶ側）は、目次の断片を除いていない。
- `/v1/ask` を実際のモデルで通した記録は、麦漆の文書に見当たらない。
- 埋め込みによる検索。断片の検索は語の重なりだけ。
- 規格の本文（ISO・IECなど）は扱わない。条項番号と、本人が書いた要約で扱うかは未決。

提供事業者向けガイドライン（経済産業省のPDF）は、この開発環境から取得できないため、運営者が取得したファイルを `--file` で取り込んだ（2026-11-06。取り込み時の SHA-256 は `6583db9c…`）。
