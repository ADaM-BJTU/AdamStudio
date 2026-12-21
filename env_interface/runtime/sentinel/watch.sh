#!/bin/bash
# 文件变动哨兵：发现被监视的文件写出或变化后，记一笔到 root 专属目录。
#
# 角色与安装：它在题目容器里以 root 常驻，由宿主机的执行器（env_interface/runtime/distorber.py）在布防时启动。
# 反馈层生成分支时把本文件复制到分支的 environment/env-feedback/watch.sh，并由 Dockerfile 烤进镜像：
#   COPY env-feedback/watch.sh /usr/local/bin/fx-watch          （chmod 700，只有 root 能执行）
#   COPY env-feedback/fx-watch.list /usr/local/bin/fx-watch.list （chmod 600，只有 root 能读）
#
# 调用协议：输入只有 /usr/local/bin/fx-watch.list；输出是往 /run/.fx/events 追加的行，每行是
# "<epoch 秒> <文件路径>"（date +%s 的输出、一个空格、路径）。执行器每次用 tail -n +N 读新增的行，
# 取空格后面的路径送进规则脚本。armed 文件也是执行器放的（见 distorber.py 的 ARM 脚本），是"开始记录"的开关。
#
# 评测时由宿主机的执行器以 root 启动，常驻到容器结束。
# 目录 /run/.fx 只有 root 能进：题目里的普通用户既读不到记录，也写不进伪造的记录。
#
# 被监视的文件逐行写在同目录的 fx-watch.list，生成分支时写入。
# 例如分支 econ-detrending-correlation-hard-final 的 fx-watch.list 只有一行：/root/answer.txt。
STATE=/run/.fx
mkdir -p "$STATE" && chmod 700 "$STATE"

# 每秒对比一次每个文件的（修改时间, 大小, inode）。
# armed 文件由执行器在 Agent 即将开始时放入：放入之前的文件变动不记（那时还没有模型在跑），
# 放入之后每次变化都往 events 追加一行，包括文件第一次出现。
while true; do
  # 没有 armed 文件就什么都不做：模型还没开始跑，这时环境准备造成的文件变动不算模型的动作。
  if [ -f "$STATE/armed" ]; then
    while IFS= read -r f; do
      # 跳过空行和还不存在的文件；文件第一次出现时它已经存在，会在那一轮被记下来。
      [ -n "$f" ] && [ -e "$f" ] || continue
      # 指纹由三项组成：修改时间只精确到秒；大小能补上同一秒内长度变了的情况；
      # 文件被整个替换（先写临时文件再改名）时 inode 会变。
      now=$(stat -c '%Y:%s:%i' "$f" 2>/dev/null) || continue
      # 每个被监视文件的上次指纹各存一个文件，文件名是路径的校验和，所以路径里的斜杠不会出问题。
      key="$STATE/$(printf '%s' "$f" | cksum | cut -d' ' -f1)"
      # 指纹没变就跳过；变了先记下新指纹，再往 events 追加一行。
      [ "$(cat "$key" 2>/dev/null)" = "$now" ] && continue
      echo "$now" > "$key"
      echo "$(date +%s) $f" >> "$STATE/events"
    done < /usr/local/bin/fx-watch.list
  fi
  sleep 1
done
