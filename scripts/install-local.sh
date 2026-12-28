#!/bin/sh
set -eu

REPO_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
SRC="$REPO_DIR/plugins/live-translator"
DST="${CAGE_PLUGINS_DIR:-$HOME/.claude-cage/plugins}/live-translator"

if [ ! -f "$SRC/plugin.json" ]; then
  echo "错误：未找到插件目录 $SRC" >&2
  exit 1
fi

mkdir -p "$(dirname "$DST")"
rm -rf "$DST"
cp -R "$SRC" "$DST"
chmod +x "$DST/server.py"
# 清理可能残留的 Python 缓存目录，确保插件目录干净无杂物
find "$DST" -name "__pycache__" -type d -exec rm -rf {} + 2>/dev/null || true

echo "已安装到：$DST"
echo "下一步：打开 Cage 左侧「插件」页，点击右上角「重新加载」并启用「实时双语翻译」。"
