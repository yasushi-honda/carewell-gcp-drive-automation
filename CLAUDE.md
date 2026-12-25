# Claude Code Spec-Driven Development

Kiro-style Spec Driven Development implementation using claude code slash commands, hooks and agents.

---

## 👋 新しいAIエージェントへ

**このプロジェクトを初めて担当する場合、以下を順番に読んでください（所要時間: 10分）**

### 📖 ステップ1: システムを理解する（5分）

**必読ドキュメント**:
1. **docs/QUICKSTART.md** - 5分でわかるシステム概要
   - システムアーキテクチャ図（Mermaid）
   - Firestoreスキーマ図（Mermaid）
   - 重要な設定値

2. **このファイルの次セクション** - 🚨 CRITICAL: READ THIS FIRST

### 📖 ステップ2: トラブル対応を学ぶ（3分）

**必読ドキュメント**:
1. **docs/troubleshooting.md** - トラブルシューティングフローチャート
2. **docs/common-mistakes.md** - 過去13の重大インシデント詳細記録
3. **このファイルの Common Mistakes セクション** - インシデント要約表

### 📖 ステップ3: 詳細を深掘りする（必要時）

**参照ドキュメント**:
1. **docs/architecture-overview.md** - 詳細アーキテクチャ
2. **.serena/memories/incident_response_lessons.md** - 教訓とチェックリスト
3. **.kiro/steering/** - 設計仕様（Steering Documents）

### ✅ オンボーディング完了の確認

以下の質問に答えられれば、オンボーディング完了です：

- [ ] Firestore のデータベース名は？ → 年度ごとに分離済み。`src/config/classes.py`の`resolve_firestore_database_id()`で解決（現在＝令和8年度は`carewell-2026`。令和7年度以前の`carewell-native`は別DBとして残存中——クライアント読み取りのdeny-all化はPR-2で実施予定、まだ未実施。2026-09-14 PR-1対応、詳細: `docs/SERVICE_SHUTDOWN_AND_RESUME.md`「年度切替チェックリスト」）
- [ ] 正しいコレクションパスは？ → `submissions/{class}/tasks/{task}/files/`
- [ ] 現在のクラス数は？ → 令和8年度（2026年度）は10クラス (№01〜10、№06・07は今年度から追加) を計画中。ただしDrive/Sheets保存先が未検証のため`src/config/classes.py`のscripts側エントリは無効化中（詳細: `docs/SERVICE_SHUTDOWN_AND_RESUME.md`「令和8年度再開ステータス」）
- [ ] 課題ファイルの収集はどこで動いているか？ → **2026-12-25 から常時稼働機(LaunchDaemon、30分ごと)**。提出元ポータルが Cloud Run を 403 で拒否したため。Cloud Scheduler の収集ジョブは PAUSED のままにする(resume すると常時稼働機は実行しない)。手順: `docs/local-collector-runbook.md`
- [ ] Cloud Scheduler ジョブ数は？ → **2026-12-25 以降、ファイル収集ジョブはすべて PAUSED**(収集は常時稼働機。以下の ENABLED の記述はそれ以前の状態)。全32ジョブ（ENABLED20/PAUSED12、2026-12-24時点）。ファイル収集は課題①が№01〜09、課題②が№01〜10でENABLED（№07〜09の課題②は2026-12-24にresume・出欠確認まで完了）。№08はポータル上の名称が「№08（山形県対象）」のため`PORTAL_CLASS_NAME_ALIASES`で対応（PR #110）。**№10（短縮版）は課題②のみ実施**で、課題①ジョブはPAUSED（詳細は`docs/class-rollout-runbook.md`「№10（短縮版）は課題②のみ」）。レガシー`pattern1〜10`（別システム管理・触らない）は2026-12-24の確認でPAUSED。旧`student-sync-daily`はPAUSED（令和8年度は無効化）、`carewell-attendance-roster-sync`（出欠管理名簿→Firestore同期、15分間隔）はENABLED。詳細: `docs/SERVICE_SHUTDOWN_AND_RESUME.md`
- [ ] 問題発生時に最初にやることは？ → CLAUDE.md CRITICAL を読む
- [ ] Cloud Run ログの確認コマンドは？ → `gcloud logging read ...`（収集結果の一覧は氏名が出ない`scripts/check_collection_status.py`、収集から表示までの突合は`scripts/verify_task_rollout.py`。ログを広い条件で引くとダウンロード行に受講者の氏名が出る）
- [ ] 収集の入口（提出元ポータル）のURLは？ → `https://jaccw-carewel.study.jp/?_admin`（管理者用。`/` は受講者向けの `/rpv/` に振り分けられ、収集には使えない。2026-12-14のメンテナンスで変更、`CarewellSelectors.BASE_URL`、インシデント #19）
- [ ] Dashboard の URL は？ → `https://carewell-dashboard-2026.web.app/`
- [ ] 受講生同期の自動実行タイミングは？ → 毎日 JST 02:00
- [ ] Dashboardの内容確認（件数・表示の確認）にログインは要るか？ → **不要**（閲覧系は認証で塞いでいない）。ユーザーにログインを頼まない。管理者ログインは手動同期など書き込み系だけ（`docs/admin-authentication.md`、runbook「Dashboardの確認」）
- [ ] 手動同期ボタンの出し方は？ → 管理者許可リスト（Firestore `admins` コレクション）登録済みアカウントでDashboardにログイン（Issue #12、詳細: `docs/admin-authentication.md`）
- [ ] 受講生を無効化する方法は？ → Google Sheets L列「無効」にチェック

**次のステップ**: 実際の作業を開始する前に、必ず下記の「🚨 CRITICAL」セクションを読んでください。

---

## 🚨 CRITICAL: READ THIS FIRST 🚨

### Before ANY bug fix or incident response:

**MANDATORY CHECKLIST** (complete in this exact order):

1. ✅ Read `CLAUDE.md` → "Incident Response Workflow" section
2. ✅ Read `docs/CLASS01_TIMEOUT_ANALYSIS.md` (if pagination/timeout related)
3. ✅ Read relevant memory files (`incident_response_lessons`, etc.)
4. ✅ Check past commits for similar issues (`git log --grep="keyword"`)
5. ✅ ONLY THEN start investigation/coding

**NEVER skip steps 1-3. EVER.**

If you start coding before completing steps 1-3, **STOP IMMEDIATELY** and read the documents.

**Why this matters**: 同じ問題が既に解決されている可能性が高い。ドキュメントを読まずにコードを書くことは時間の無駄であり、同じ失敗を繰り返すことになる。

---

## Project Context

### Paths
- Steering: `.kiro/steering/`
- Specs: `.kiro/specs/`
- Commands: `.claude/commands/`

### Steering vs Specification

**Steering** (`.kiro/steering/`) - Guide AI with project-wide rules and context
**Specs** (`.kiro/specs/`) - Formalize development process for individual features

### Active Specifications
- **carewell-drive-automation**: Carewell Webサービスからのファイル自動取得・Google Drive保存・スプレッドシート記録システム
- **carewell-dashboard**: Firestore提出ファイルメタ情報可視化ダッシュボード（講師向けWebインターフェース）
- **firestore-schema-improvement**: Firestoreスキーマ改善 - タスク親ドキュメント追加による動的課題管理対応
- Check `.kiro/specs/` for active specifications
- Use `/kiro:spec-status [feature-name]` to check progress

## Development Guidelines
- Think in English, but generate responses in Japanese (思考は英語、回答の生成は日本語で行うように)

## Dashboard Development Workflow

**IMPORTANT: ローカル開発環境を使用しないワークフロー**

Dashboard (`dashboard/`ディレクトリ) の開発では、以下のルールを厳守してください：

### 禁止事項
- ❌ `npm run dev` (ローカル開発サーバー起動)
- ❌ `npm run build` (ローカルビルド実行)
- ❌ `npm install` (dashboardディレクトリでの依存関係インストール)
- ❌ その他、`dashboard/`ディレクトリ内でのnpmコマンド実行

### 必須ワークフロー
1. **コード変更**: コンポーネント・composables・設定ファイル等を編集
2. **Git操作**: `git add` → `git commit` → `git push origin main`
3. **自動デプロイ**: GitHub Actionsが自動実行
   - 依存関係インストール
   - 本番ビルド
   - Firestore Security Rulesデプロイ
   - Firebase Hostingデプロイ
4. **動作確認**: https://carewell-dashboard-2026.web.app/ で確認

### 理由
- CI/CDパイプラインで全て自動化済み
- ローカル環境のセットアップ不要
- 環境差異によるトラブル回避
- デプロイフローの統一

## Workflow

### Phase 0: Steering (Optional)
`/kiro:steering` - Create/update steering documents
`/kiro:steering-custom` - Create custom steering for specialized contexts

Note: Optional for new features or small additions. You can proceed directly to spec-init.

### Phase 1: Specification Creation
1. `/kiro:spec-init [detailed description]` - Initialize spec with detailed project description
2. `/kiro:spec-requirements [feature]` - Generate requirements document
3. `/kiro:spec-design [feature]` - Interactive: "Have you reviewed requirements.md? [y/N]"
4. `/kiro:spec-tasks [feature]` - Interactive: Confirms both requirements and design review

### Phase 2: Progress Tracking
`/kiro:spec-status [feature]` - Check current progress and phases

## Development Rules
1. **Consider steering**: Run `/kiro:steering` before major development (optional for new features)
2. **Follow 3-phase approval workflow**: Requirements → Design → Tasks → Implementation
3. **Approval required**: Each phase requires human review (interactive prompt or manual)
4. **No skipping phases**: Design requires approved requirements; Tasks require approved design
5. **Update task status**: Mark tasks as completed when working on them
6. **Keep steering current**: Run `/kiro:steering` after significant changes
7. **Check spec compliance**: Use `/kiro:spec-status` to verify alignment

## Incident Response Workflow

### 🚨 When Production Issues Occur

**Follow this checklist BEFORE starting investigation:**

1. **Read Documentation First** (Priority: 🔴 CRITICAL)
   ```bash
   # Step 1: Check this file's Critical Configuration section
   # Step 2: Review past incidents in "Common Mistakes to Avoid"
   # Step 3: Read memory files
   ```

2. **Understand Environment Constraints**
   - ⚠️ Local Firestore access may fail (DNS resolution issues)
   - ✅ Use Cloud Run logs for verification: `gcloud logging read "resource.type=cloud_run_revision..."`
   - ✅ Use Dashboard for visual verification: https://carewell-dashboard-2026.web.app/
   - ✅ Production environment is the source of truth

3. **Plan Before Executing**
   - 🎯 Identify root cause in code/configuration
   - 🔧 Fix the root cause first (don't apply band-aids)
   - 📝 Create automation scripts for bulk operations
   - ✅ Document the solution and lessons learned

4. **Avoid Common Pitfalls**
   - ❌ DON'T retry operations known to fail in local environment
   - ❌ DON'T manually fix items one-by-one (create bulk scripts instead)
   - ❌ DON'T skip documentation review
   - ❌ DON'T leave hanging background processes
   - ✅ DO clean up test artifacts and processes
   - ✅ DO commit and document your findings

### 📊 Recommended Investigation Tools

```bash
# Cloud Run Logs (PREFERRED for verification)
gcloud logging read "resource.type=cloud_run_revision AND
  resource.labels.service_name=carewell-file-collector" --limit 50

# Cloud Scheduler Status
gcloud scheduler jobs describe JOB_NAME --location=asia-northeast1

# Dashboard (Visual Verification)
# https://carewell-dashboard-2026.web.app/
```

## Critical Configuration & Design Document Reference

### ⚠️ MUST READ BEFORE ANY CODE CHANGES

**Before modifying ANY code related to the following areas, you MUST:**

1. Read the relevant design documents listed below
2. Verify the current implementation matches the design specifications
3. Document any deviations in the change description

### Critical Configuration Values

**DO NOT CHANGE without consulting design documents:**

#### Firestore Configuration

- **Database Name**: NEVER hardcode a literal. Resolve via `resolve_firestore_database_id()`
  in `src/config/classes.py` (year-scoped: `令和8年度`=`carewell-2026`, `令和7年度`=`carewell-native`).
  Deny-all client rules for the prior year's DB are a separate follow-up (PR-2), not yet applied
  as of the 2026-09-14 PR-1 cutover. NEVER use `(default)`
  - Reference: `.kiro/steering/firestore-critical-config.md` Rule 1
  - Reference: `docs/SERVICE_SHUTDOWN_AND_RESUME.md`「年度切替チェックリスト」
  - Test (unit/integration, emulator): `carewell-native`のままでよい（本番DB選択とは無関係）

- **Collection Path Structure**:

  ```text
  submissions/{class_name}/tasks/{task_id}/files/{composite_key}
  ```

  - Reference: `.kiro/specs/firestore-schema-improvement/design.md` Line 51-75
  - OLD (incorrect): `{class_name}/{task_id}/documents/{composite_key}`
  - NEW (correct): Use path above

- **Parent Document Fields**:
  - `task_id` (string): Task identifier (e.g., "課題①")
  - `task_pattern` (string): Task display name (e.g., "課題①業務分析　※～11/3〆切")
  - `file_count` (number): Atomic increment using `firestore.Increment(1)`
  - `created_at` (timestamp): Document creation time
  - `last_updated` (timestamp): Last update time
  - Reference: `.kiro/specs/firestore-schema-improvement/design.md` Line 493-497

#### Required Parameters for Firestore Operations

**When calling `record_upload()`, ALL parameters are required:**

- `class_name`, `task_id`, `student_name`, `student_id`
- `filename`, `drive_file_id`, `drive_folder_id`, `submit_date`
- `metadata` (optional)
- **`task_pattern`** (MUST pass from Cloud Scheduler request)
  - Reference: `.kiro/specs/firestore-schema-improvement/requirements.md` Line 98-102
  - Common mistake: Forgetting to pass this parameter → defaults to `task_id`

### Design Document Reference Checklist

**Before modifying these files, read the corresponding design docs:**

| File Path | Required Reading | Key Sections |
|-----------|-----------------|--------------|
| `src/firestore_service.py` | `.kiro/specs/firestore-schema-improvement/design.md` | Lines 351-430, 493-502 |
| `src/main.py` | `.kiro/specs/firestore-schema-improvement/requirements.md` | Lines 96-104 |
| `tests/conftest.py` | `docs/firestore-schema-improvement-implementation.md` | Lines 520-536 |
| `tests/integration/test_file_upload.py` | `.kiro/specs/firestore-schema-improvement/design.md` | Lines 51-75 (path structure) |

### Code Change Checklist

Before committing changes to Firestore-related code:

- [ ] Read the design document sections listed above
- [ ] Verify database name is resolved via `resolve_firestore_database_id()` (NOT a hardcoded literal, NOT `(default)`)
- [ ] Verify collection path uses correct structure
- [ ] Verify all required parameters are passed (especially `task_pattern`)
- [ ] Check if parent document fields match design specification
- [ ] Verify atomic operations use `firestore.Increment(1)` for `file_count`
- [ ] Run unit tests to ensure no regressions
- [ ] Run integration tests with Firestore Emulator

### Common Mistakes to Avoid

**📖 詳細な記録は `docs/common-mistakes.md` を参照してください**

過去のインシデントから学んだ教訓の要約：

| # | インシデント | 日付 | 影響 | 重要な教訓 |
|---|------------|------|------|-----------|
| 1 | Database Name Mistake | 2025-11-04 | Firestore接続失敗 | ✅ 必ず `carewell-native` を使用（`(default)` は不可） |
| 2 | Missing task_pattern | 2025-11-04 | メタデータ不正 | ✅ Cloud Scheduler リクエストから全パラメータを渡す |
| 3 | Collection Path Mistake | - | 重複チェック失敗 | ✅ 新パス: `submissions/{class}/tasks/{task}/files/` を使用 |
| 4 | Dashboard Schema Mismatch | 2025-11-05 | Dashboard データ不可視 | ✅ コーディング前に Steering Document を確認 |
| 5 | Iframe Context Error | 2025-11-08 | Page 2+ 100% 失敗 | ✅ Frame 更新 + 全エラーハンドラーに go_back() |
| 6 | Playwright Invalid API | 2025-11-05 | 全学生失敗 | ✅ Playwright の Auto-waiting を活用 |
| 7 | Cloud Run Timeout | 2025-11-06 | 15分タイムアウト | ✅ Scheduler と Cloud Run の両方のタイムアウトを確認 |
| 8 | Deployed Code Not Running | 2025-11-06 | 修正未反映 | ✅ デプロイ後: revision/traffic/logs の3点確認 |
| 9 | ASP.NET Pagination Delay | 2025-11-06 | 42.2% 未収集 | ✅ プロパティ更新を明示的に検証（auto-wait なし） |
| 10 | Deleting Critical STEP 1 | 2025-11-07 | 50% 収集失敗 | ✅ コード削除前にドキュメントで目的を確認 |
| 11 | Assuming Parameter Names | 2025-11-08 | Page 2+ 0% 成功 | ✅ DevTools で実際の HTML/パラメータを検証 |
| 12 | Phase 1 go_back Skip | 2025-11-08 | 2人目以降失敗 | ✅ 必須処理をスキップせず、タイムアウト短縮で最適化 |
| 13 | Firestore Index Missing | 2025-11-10 | 25分タイムアウト | ✅ **全インデックスを `firestore.indexes.json` で管理（IaC 徹底）** |
| 14 | Dashboard Class Display Confusion | 2025-11-18 | 誤解による作業 | ✅ **Dashboard の2つのクラス表示機能の違いを理解**（詳細: `docs/DASHBOARD_CLASS_DISPLAY.md`） |
| 15 | Sheets Sync Silent Failure | 2025-01-28 | 5件データ欠落 | ✅ **外部API呼び出しはリトライ + ステータス追跡必須** |
| 16 | External File Dependency Before Self-Check | 2026-09-11 | 外部作業用ファイルへの永続依存を検討しかけた | ✅ **クライアント/委託先に依頼・外部ファイルに依存する前に、自プロジェクト群内の既存データソースを確認**（詳細: `docs/common-mistakes.md` #16） |
| 17 | Timeout Misdetected as Confirmed Zero | 2026-09-11 | 提出0件をログのみで断定しかけた | ✅ **ログの数値だけで断定せず直接ソースを確認。タイムアウト＝異常とタイムアウト＝正常(要素不在)を区別**（詳細: `docs/common-mistakes.md` #17） |
| 18 | Class Not Found Misread as Not Yet Created | 2026-11-14 | №08の収集が始まらず、先方へ誤った依頼をしかけた | ✅ **ログの「見つからない=未作成」を直接確認せず断定しない。完全一致の探索は表記ゆれ（接尾辞等）で「存在しない」と同じ結果になる**（詳細: `docs/common-mistakes.md` #18） |
| 19 | Portal Entry URL Split into Learner / Admin | 2026-12-14 | 全クラスの収集が18:00 JST以降ログインで停止 | ✅ **提出元ポータルの画面が大きく変わって見えたら、セレクタの改修より先に入口URL・役割別の入口を疑い、運営側に確認する**（管理者用は`/?_admin`、`/`は受講者向け。詳細: `docs/common-mistakes.md` #19） |

### 🚨 最重要パターン

**パターン1: ドキュメント確認なしのコード変更**
- インシデント #1, #4, #10, #12
- 教訓: **コーディング前に必ずドキュメント/仕様を確認**

**パターン2: 検証なしの仮定**
- インシデント #9, #10, #11
- 教訓: **DevTools/ログで実際の動作/値を検証してから実装**

**パターン3: 複数箇所の設定見落とし**
- インシデント #7（Cloud Scheduler + Cloud Run）
- インシデント #7 Follow-up（手動設定 + GitHub Actions）
- 教訓: **設定は2箇所以上に存在する可能性を常に確認**

**パターン4: Infrastructure as Code (IaC) の不徹底**
- インシデント #13（手動作成インデックス + 自動デプロイ）
- 教訓: **手動インフラ変更は必ずコードに記録（"コードにないものは存在しない"）**

**パターン5: デプロイ後の検証不足**
- インシデント #8
- 教訓: **GitHub Actions 成功 ≠ 新コード実行中を忘れずに**

**パターン6: 複数の類似機能の混同**
- インシデント #14（Dashboard のクラス表示）
- 教訓: **同じ「クラス表示」でも、データソースと更新方法が異なる場合がある**
- 参照: `docs/DASHBOARD_CLASS_DISPLAY.md`

**パターン7: 外部APIのサイレント失敗**
- インシデント #15（Google Sheets同期）
- 教訓: **外部API呼び出しはリトライ + ステータス追跡 + 定期整合性チェック**
- 参照: `src/sheets_retry.py`, `scripts/check_all_spreadsheets_consistency.py`

**パターン8: 自社内データソース優先確認の欠如**
- インシデント #16（受講者リストへの日介番号供給元）
- 事象: クライアントから届いた社内作業用ファイルにIMPORTRANGEで永続依存する設計を検討しかけたが、実際には別プロジェクト `carewell-moushikomi-csv` の公式申込データ（jaccw自社管理・Team1〜10タブ）に同じ日介番号情報が既に存在し、突合で246/254件が完全一致（日介番号の食い違いゼロ）することが判明
- 教訓: **外部（クライアント/委託先）へのデータ依頼・外部ファイルへの数式依存を検討する前に、まず自プロジェクト群内で既に保有・管理している公式データソースがないか確認する。ただし過剰な調査は不要 — 「他に確認すべき自社内ソースの候補があるか」を一度立ち止まって考える程度で十分**

**パターン9: タイムアウトと正常系（対象不在）の混同**
- インシデント #17（提出0件検知）
- 事象: 提出0件のページは対象要素（`tr.standard_grid_item`）自体が存在しないため、行要素の`wait_for_selector`が必ずタイムアウトする。このタイムアウトを汎用的に捕捉し「0件」として扱っていたため、「本当に0件」と「取得失敗で0件に見えているだけ」を区別できなかった。ログの"0件"表示のみで実データの不在を断定し、decision-makerに指摘されて発覚
- 教訓: **ログの数値だけで実世界の状態を断定せず、可能な場合は直接ソースを確認する。「タイムアウト＝異常」と「タイムアウト＝正常の一形態（対象要素が存在しないケース）」を区別する設計にし、正規のゼロ件メッセージ等で先に判定してからタイムアウト待機に入る**
- 参照: `carewell-moushikomi-csv/CLAUDE.md`「令和8年度シーズン運用状況」（申込状況スプレッドシートID、Team1〜10=№01〜10対応）

**詳細な教訓・解決策・チェックリストは `docs/common-mistakes.md` を参照**

## Steering Configuration

### Current Steering Files

Managed by `/kiro:steering` command. Updates here reflect command changes.

### Active Steering Files

- `product.md`: Always included - Product context and business objectives
- `tech.md`: Always included - Technology stack and architectural decisions
- `structure.md`: Always included - File organization and code patterns

### Custom Steering Files

<!-- Added by /kiro:steering-custom command -->
<!-- Format:
- `filename.md`: Mode - Pattern(s) - Description
  Mode: Always|Conditional|Manual
  Pattern: File patterns for Conditional mode
-->

- `dashboard-workflow.md`: Conditional - `dashboard/**` - Dashboard開発時のローカル環境使用禁止とGitHub Actions CI/CDワークフロー
- `firestore-critical-config.md`: Always - Firestore設定値・設計仕様参照ルール（データベース名・パス構造・必須パラメータ）

### Inclusion Modes

- **Always**: Loaded in every interaction (default)
- **Conditional**: Loaded for specific file patterns (e.g., "*.test.js")
- **Manual**: Reference with `@filename.md` syntax
