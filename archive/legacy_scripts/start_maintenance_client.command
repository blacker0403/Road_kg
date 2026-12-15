#!/bin/zsh
# Double-click on macOS to start the workspace or reopen an existing instance.
set -eu
cd "${0:A:h:h}"
url=http://127.0.0.1:8771
ready() {
    /usr/bin/curl --noproxy '*' -fsS --max-time 2 "$url/api/workspace" 2>/dev/null | /usr/bin/grep -q '"session_version":1'
}
if ready; then
    exec /usr/bin/open "$url/"
fi
echo "正在核对本地养护资料。关闭此窗口将停止本次服务。"
environments/agent/.venv/bin/python -B scripts/maintenance_client.py &
server=$!
trap 'kill -TERM "$server" 2>/dev/null || true' EXIT INT TERM HUP
for attempt in {1..90}; do
    if ready; then
        /usr/bin/open "$url/"
        wait "$server"
        exit $?
    fi
    kill -0 "$server" 2>/dev/null || { echo "启动未成功，请看上面的错误信息。"; exit 1; }
    sleep 1
done
echo "服务未在预期时间内就绪，请检查本机 8771 端口及数据版本。"
exit 1
