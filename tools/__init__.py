"""项目最底层的共用工具：被 env_interface、harnesses 和 Studio 后端使用，自己不依赖项目里的其他包。

- records.py：JSON 记录的原子读写、标识符校验、时间戳与 ID 的格式；
- llm_config.py：把 envscaler/shared/llm.yaml 翻译成各 runner 的环境变量；
- metrics.py：统一效率指标（token、美元成本、工具调用）的协议、采集、计价与验收门禁。

只依赖标准库和第三方包 pyyaml、pydantic；metrics.py 解压 zstd 时可选依赖 zstandard。
"""
