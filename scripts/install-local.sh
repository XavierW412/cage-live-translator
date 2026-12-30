#!/bin/sh
set -eu

REPO_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
SRC="$REPO_DIR/plugins/live-translator"
DST="${CAGE_PLUGINS_DIR:-$HOME/.claude-cage/plugins}/live-translator"

if [ ! -f "$SRC/plugin.json" ]; then
  echo "错误：未找到插件目录 $SRC" >&2
  exit 1
fi

parent=$(dirname "$DST")
mkdir -p "$parent"
if [ -L "$DST" ] || { [ -e "$DST" ] && [ ! -d "$DST" ]; }; then
  echo "拒绝覆盖非常规插件目录" >&2
  exit 1
fi
# 先在相邻目录完整校验，再移动旧版。备份不放入插件扫描目录。
work=$(mktemp -d "$parent/../live-translator-backup-XXXXXXXX")
stage="$work/new"
backup="$work/live-translator"
restore() {
  if [ -d "$backup" ] && [ ! -e "$DST" ]; then
    mv -T "$backup" "$DST" || echo "请从 $backup 恢复旧版" >&2
  fi
  rm -rf "$stage"
  rmdir "$work" 2>/dev/null || true
}
trap restore EXIT
trap 'exit 1' INT TERM HUP
cp -R "$SRC" "$stage"
diff -qr "$SRC" "$stage"
chmod +x "$stage/server.py"
find "$stage" -name "__pycache__" -type d -prune -exec rm -rf {} +
python3 -IB - "$stage" <<'CHECK'
from pathlib import Path
import json, sys
root = Path(sys.argv[1])
if json.loads((root / "plugin.json").read_text())["name"] != "live-translator":
    raise SystemExit("插件标识不正确")
compile((root / "server.py").read_bytes(), "server.py", "exec")
translations = json.loads((root / "i18n.json").read_text(encoding="utf-8"))
if not translations.get("zh-CN", {}).get("description") or not (root / "icon.svg").is_file():
    raise SystemExit("插件缺少语言说明或图标")
for name in ("view/app.js", "view/style.css", "view/index.html", "i18n.json"):
    if not (root / name).is_file():
        raise SystemExit("插件缺少 " + name)
CHECK
if [ -d "$DST" ]; then
  mv -T "$DST" "$backup"
  echo "已备份到 $backup"
fi
mv -T "$stage" "$DST"

echo "已安装到：$DST"
echo "下一步：打开 Cage 左侧「插件」页，点击右上角「重新加载」并启用「实时双语翻译」。"
