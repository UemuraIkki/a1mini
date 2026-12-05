<p align="left">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/logo-wordmark-dark.svg">
    <img src="assets/logo-wordmark-light.svg" height="44" alt="A1Bench">
  </picture>
</p>

# A1Bench — Bambu Lab A1 mini カスタム制御プラットフォーム

Bambu Studio / 公式クラウドを経由せず、**A1 mini 本来の強み（振動補償 `M970`/`M975`・自動ベッドレベリング `G29`/`G29.1`・動的流量キャリブレーション `M983`/`M984`・ノズルワイプ）を活かしたまま**、有志研究の独自 G-code や温度・速度設定で印刷・監視できるローカル制御システムです。

- **コアエンジン + `.gcode.3mf` パッカー**（Python 3.13）
- **T3 Code / Antigravity 用 MCP サーバー（14ツール）＆ Skill**
- **PC / スマホ（375px）両対応 PWA カスタム Web UI**（React + Vite + TypeScript + Tailwind CSS v4）

---

## 主な特徴

### 1. A1 mini 純正機能 × 有志 G-code の両立
`src/a1mini/gcode/templates.py` が純正 Start / End G-code を `;=== A1MINI_STOCK_START_BEGIN/END ===`・`;=== A1MINI_STOCK_END_BEGIN/END ===` セクションとして生成・管理し、以下を個別に ON/OFF・調整できます。

- **振動補償 (`M970.3 Q1 A7 K0 O2` / `M975 S1`)**：フルスイープ計測または高速スタート（保存済み入力シェーピングのみ有効化）を選択可能
- **自動ベッドレベリング (`G29`)・プレート別 Z オフセット (`G29.1 Z...`)**：`textured_pei` (`-0.02mm`) / `smooth_pei` (`0mm`) / `cool_plate` (`0mm`) または任意オフセット指定
- **動的流量キャリブレーション (`M983` / `M984`)・ノズルワイプ**

この枠組みの中で、以下 2 パターンのカスタム G-code を安全に統合します：

1. **スライス後ポストプロセス**（`.gcode` / `.gcode.3mf` / `.stl` + OrcaSlicer/Bambu CLI 連携）
   - `brick_layers`: 内壁/外壁ループを交互に Z シフトし、層間結合を強化
   - `thermal_gradient`: Z 高さのゾーンごとにノズル・ベッド温度・ファン速度を自動切替（温度タワー等）
   - `overhang_tuning`: オーバーハング・ブリッジ区間の速度・流量・冷却ファンを最適化し区間後に復帰
   - `flow_pressure`: 流量 (`M221`)・速度 (`M220`)・加速度 (`M204`)・Pressure Advance (`M900 K`) を一括調整
   - **ユーザー独自プラグイン**: `data/user_processors/*.py` に `GCodeProcessor` サブクラスを置くだけで自動読み込み
2. **直接生成 G-code ラッパー (`direct_gcode`)**
   - FullControl GCode Designer や数式生成スクリプト（非平面パス含む）から不要な他機種ヘッダ・フッタを除去
   - A1 mini ベッド中央 `(90, 90)` への自動センタリング、座標/押出モード (`G90`/`G91`, `M82`/`M83`) 自動整合、純正 Start/End でサンドイッチし `.gcode.3mf` へ自動パック
   - ワンクリック試作用サンプル生成機能付き（非平面サイン波花瓶 `fullcontrol_wave_vase` / 温度タワー `temp_tower`）

### 2. ハードウェア保護バリデータ & 二段階安全ゲート
- 造形本体移動の稼働範囲チェック（`180 × 180 × 180 mm`）
- 温度上限チェック（ノズル `0–300 °C`、ベッド `0–80 °C`）
- 危険コマンド（`M502`, `M999`, `M112`）および構文異常のブロック
- **印刷開始ゲート**：MCP（`upload_and_print`）および Web API（`POST /api/jobs/{id}/print`）のどちらも、`confirm_safety_checked: false` ではドライラン要約を返すのみで実機送信を行いません。`confirm_safety_checked: true` かつバリデーションエラー 0 件の場合のみ FTPS アップロードと MQTT `project_file` 印刷開始を実行します。

### 3. ローカル LAN 通信（クラウド不要）& 完全モックモード
- **LAN モード (`mode=lan`)**：A1 mini の **LAN Only Mode + Developer Mode** 向けに以下を実装
  - **MQTT over TLS (`8883`)**：1接続共有・差分レポート統合・`info.module` ファームウェア取得・`vt_tray` 外部スプール解析
  - **Implicit FTPS (`990`)**：TLS session reuse 対応＋Bambu `BBL-P003 FTP Server` 向けの無停止 `storbinary`/`retrbinary`
  - **カメラ (`6000`)**：A1 mini 独自 80B 認証 + 16B ヘッダ JPEG-over-TLS ストリーム（`1680×1080`）
  - **SSDP (`2021`) + 読み取り専用接続診断**：3 系統を個別に検査し、接続失敗時の案内を表示
- **モックモード (`mode=mock`)**：実機なしでも加熱→振動補償→ABL→流量キャリブレーション→造形→完了/一時停止/停止とライブカメラ画像をシミュレート

---

## ディレクトリ構成

```text
src/a1mini/
  config.py, models.py, jobs.py, cli.py, mcp_server.py
  api/                  # FastAPI (REST / WebSocket / MJPEG / SPA配信)
  gcode/                # templates, parser, validator, packer, slicer, pipeline
    processors/         # brick_layers, thermal_gradient, overhang_tuning, flow_pressure, direct_gcode
  presets/              # PresetStore + ビルトイン 6 プリセット
  printer/              # Implicit FTPS, MQTT, Camera 6000, Discovery, LAN/Mock クライアント
web/                    # React 19 + Vite + TypeScript + Tailwind CSS v4 (PWA)
.agents/skills/a1mini-custom-print/
                        # T3 Code / Antigravity 用 Skill & リファレンス
scripts/install_t3_mcp.py
scripts/deploy/         # Pull型 CD スクリプト & systemd ユーザーユニット
scripts/ap/             # Linux 向け STA+AP 併用仮想 Wi-Fi AP スクリプト
.github/workflows/      # GitHub Actions CI/CD (テスト・ビルド・リリース配信)
mcp_config.example.json
tests/
DESIGN.md
```

---

## セットアップ & 起動方法

### 1. 依存インストール & 環境変数
```bash
uv sync --dev
cd web && pnpm install && pnpm build && cd ..
cp .env.example .env
chmod 600 .env
```

`.env`（`.gitignore` 済み）に接続情報を記入します（A1 mini 本体の「設定 → LAN Only Mode / Developer Mode」で確認）：
```dotenv
A1MINI_MODE=lan
A1MINI_HOST=192.168.x.x
A1MINI_SERIAL=0300XXXXXXXXXXX
A1MINI_ACCESS_CODE=12345678
```
> **Wi-Fi 接続のヒント（寮・学内 Wi-Fi 等）**：ルーターのクライアント分離機能で Mac から A1 mini へ到達できない（`No route to host`）場合は、Mac と A1 mini の両方を同じ **2.4 GHz Wi-Fi またはスマートフォンテザリング（iPhone は「互換性を優先」を ON）** に接続し、A1 mini に割り当てられた新しい IP を `.env` または Web UI の Settings 画面で更新してください。

### 2. CLI コマンド
```bash
# 読み取り専用の接続診断・スライサー・設定確認
uv run a1mini doctor --mode lan

# Web UI + API サーバー起動 (http://127.0.0.1:8420)
uv run a1mini serve --host 127.0.0.1 --port 8420
# 同一LANのスマホから開く場合:
uv run a1mini serve --host 0.0.0.0 --port 8420

# G-code / .gcode.3mf の静的チェック
uv run a1mini validate path/to/part.gcode.3mf

# プリセット適用 + .gcode.3mf パッケージ生成
uv run a1mini build path/to/vase.gcode --direct --preset fullcontrol_nonplanar -o out.gcode.3mf
```

---

## T3 Code / Antigravity 連携（MCP & Skill）

### MCP サーバー登録
`scripts/install_t3_mcp.py` を使うと `~/.gemini/config/mcp_config.json` へ安全に設定を追加できます（まず `--dry-run` で確認し、`--apply` で反映）。または [mcp_config.example.json](mcp_config.example.json) の内容をそのままコピーしてください。

```bash
uv run python scripts/install_t3_mcp.py --dry-run
uv run python scripts/install_t3_mcp.py --apply
```

手動で起動して確認する場合：
```bash
uv run a1mini mcp                         # stdio トランスポート
uv run a1mini mcp --transport streamable-http --port 8421
```

### Skill（ワークスペース自動認識）
[.agents/skills/a1mini-custom-print/SKILL.md](.agents/skills/a1mini-custom-print/SKILL.md) に、安全確認手順（ステータス確認 → バリデーション → `confirm_safety_checked=false` ドライラン提示 → 明示的承認 → `confirm_safety_checked=true` 送信 → カメラ監視）および有志レシピの使い分けガイドを同梱しています。

---

## 有志プロセッサの自作・追加方法

`data/user_processors/my_processor.py` のようなファイルを作成し、`GCodeProcessor` を継承したクラスを定義すると自動で読み込まれ、CLI・MCP・Web UI（Composer）からパラメータ付きで利用できます。

```python
from a1mini.gcode.processors import GCodeProcessor, ProcessorContext


class CommentBannerProcessor(GCodeProcessor):
    name = "my_banner"
    label = "My Banner"
    description = "造形本体先頭にコメントを挿入するサンプル"
    param_schema = {"type": "object", "properties": {"note": {"type": "string", "default": "custom"}}}

    def process(self, lines: list[str], ctx: ProcessorContext) -> list[str]:
        note = str(ctx.params.get("note", "custom"))
        return [f"; USER_NOTE: {note}", *lines]
```

---

## CI/CD & Linux ホスト常駐運用

### GitHub Actions + Pull 型自動デプロイ
- [`.github/workflows/ci-cd.yml`](.github/workflows/ci-cd.yml) が PR および `main` プッシュ時に `ruff` / `pytest` / フロントエンドビルド（`web/dist/`）を検証します。
- `main` の CI 通過後、`web/dist/` を同梱した配布アーカイブ `a1bench-bundle.tar.gz` と SHA-256・メタデータ（`deploy-meta.json`）が rolling release `deploy-main` へ公開されます。
- ホスト側 Linux マシンでは [`scripts/deploy/a1bench-pull-deploy.sh`](scripts/deploy/a1bench-pull-deploy.sh) と `a1bench-cd.timer`（60 秒周期の `systemd --user` タイマー）が `deploy-main` を監視し、SHA-256 検証のうえで `.env`・`data/`・`output/` を保持したまま展開・再起動し、ヘルスチェック失敗時は前バージョンへ自動ロールバックします。

```bash
mkdir -p ~/.local/bin ~/.config/a1bench ~/.config/systemd/user
install -m 755 scripts/deploy/a1bench-pull-deploy.sh ~/.local/bin/a1bench-pull-deploy.sh
install -m 644 scripts/deploy/a1bench-cd.service scripts/deploy/a1bench-cd.timer ~/.config/systemd/user/
cat <<'EOF' > ~/.config/a1bench/cd.env
GITHUB_REPO=<owner>/<repo>
APP_DIR=/path/to/a1bench
SERVICE_NAME=a1bench.service
EOF
chmod 600 ~/.config/a1bench/cd.env
systemctl --user daemon-reload && systemctl --user enable --now a1bench-cd.timer
```

### Linux 向け仮想 Wi-Fi AP ホスティング（任意）
ルーターの AP アイソレーションで同一 LAN 上から A1 mini へ到達できない場合、Linux ホストの 2.4 GHz STA+AP 併用機能と [`scripts/ap/`](scripts/ap/install.sh) を利用して専用 AP（既定 `A1Bench-AP`、`AP_SSID` / `A1BENCH_DIR` 環境変数で調整可能）と A1 mini 自動 IP 同期を構成できます。

---

## 開発・テスト

```bash
uv run ruff check src tests scripts
uv run pytest -v
cd web && pnpm typecheck && pnpm build
```
（※ テストスイートは明示的にモック環境を使用するため、`.env` が `A1MINI_MODE=lan` の状態でも実機へコマンドを送信せず安全に完了します。）
