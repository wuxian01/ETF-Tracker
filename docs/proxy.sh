# ETF-Tracker 开发环境：代理切换辅助脚本
# 用法：source docs/proxy.sh  然后 proxy-on / proxy-off / proxy-status
# 说明：本机代理软件监听 127.0.0.1:7897（mixed 端口，HTTP/SOCKS5 均可）
# git 已单独配置全局代理，不受此脚本影响。

PROXY_HOST="127.0.0.1"
PROXY_PORT="7897"
PROXY_URL="http://${PROXY_HOST}:${PROXY_PORT}"

# 为当前会话和子进程设置代理，同时保留本机服务的直连配置。
proxy-on() {
  export HTTP_PROXY="$PROXY_URL" HTTPS_PROXY="$PROXY_URL"
  export http_proxy="$PROXY_URL" https_proxy="$PROXY_URL"
  export ALL_PROXY="$PROXY_URL" all_proxy="$PROXY_URL"
  export NO_PROXY="127.0.0.1,localhost,::1,.local" no_proxy="$NO_PROXY"
  echo "代理已开启：$PROXY_URL（git 走全局配置，无需依赖此设置）"
}

# 清除代理地址，保留直连名单及 Git 自身配置。
proxy-off() {
  unset HTTP_PROXY HTTPS_PROXY http_proxy https_proxy ALL_PROXY all_proxy
  echo "代理已关闭"
}

# 显示环境与 Git 的代理设置，并通过指定代理测试 GitHub 连通性。
proxy-status() {
  echo "--- 环境变量 ---"
  echo "HTTPS_PROXY = ${HTTPS_PROXY:-未设置}"
  echo "https_proxy = ${https_proxy:-未设置}"
  echo "--- git 配置 ---"
  echo "http.proxy  = $(git config --global --get http.proxy 2>/dev/null || echo 未设置)"
  echo "https.proxy = $(git config --global --get https.proxy 2>/dev/null || echo 未设置)"
  echo "--- 连通性测试 ---"
  curl -x "$PROXY_URL" -I -s -o /dev/null -w "GitHub: HTTP %{http_code}（%{time_total}s）\n" https://github.com --max-time 10
}
