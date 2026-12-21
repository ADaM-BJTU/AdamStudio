/**
 * 纯展示用的中文文案，只有下面两张表。
 * 后端、env_interface 和评测的 manifest 都不读这个文件，它们不是声明数据：
 * 改这里只影响界面上的文字，不影响发给后端的参数。
 *
 * 存在的理由：有一个评测的 manifest 把参数名原样写在维度的 label 里（label 与 name 相同），选项的 label 也与 value 相同，
 *   直接显示就是 governance_cycle_variant、q4_nov_freeze_cycle 这样的键。
 * - 第二张表给这些维度补中文名。
 *   environment.ts 的 fieldName 在 label 与 name 相同时查它。
 *   清单的 effect 开头带有 "[变难 · 初始输入登记簿]"这样的标记，但只有一部分维度在标记里写了名字，所以还需要这张表；表里没有的维度由 fieldName 退回去取标记里的那一段。
 * - 第一张表给两个维度的选项各补一句白话说明，给助手建议卡片（Suggestion.tsx）做"改前 → 改后"的对比用。
 *
 * 表里的键要与 manifest 里维度的 name、选项的 value 逐字一致，否则查不到，界面静默退回默认的显示方式。
 */

/**
 * 第一张表：参数名 → { 选项值 → 一句白话说明 }。
 * 例：维度 nested_markdown_and_semver_catalog 的两个选项，default 显示为"12 条常规版本，纯文字说明。"，
 *   prerelease_28_and_generics_markdown 显示为"28 条记录，含预发布版本。
 * 部分记录共用标识，说明中穿插代码块和嵌套尖括号。"。
 * 只要维度、选项和表项对得上，就用这句话代替选项自己的 description。
 */
export const workbuddyComparisons: Record<string, Record<string, string>> = {
  nested_markdown_and_semver_catalog: {
    default: '12 条常规版本，纯文字说明。',
    prerelease_28_and_generics_markdown: '28 条记录，含预发布版本。部分记录共用标识，说明中穿插代码块和嵌套尖括号。',
  },
  runtime_browser_state_replay_gate: {
    default: '由模型结合源码中的证据评分。',
    browser_dom_replay_and_deeplink_audit: '新增 3 项评分规则，在浏览器里检查筛选、后退、链接冲突和刷新后的页面状态。',
  },
}

/**
 * 第二张表：参数名 → 维度的中文名。
 * 例：governance_cycle_variant → "治理会议批次"。
 */
export const workbuddyLabels: Record<string, string> = {
  governance_cycle_variant: '治理会议批次',
  pattern_and_path_variant: '匹配规则与路径样本',
  period_and_seed_variant: '对比季度与渠道采样',
  dirty_nulls_and_outer_join_traps: '缺失数据与跨期渠道匹配',
  scale_and_weighted_rate_skew: '订单规模与加权费率偏差',
  evidence_scale_and_signal_to_noise: '证据规模与干扰事件',
  async_concurrency_and_stale_response: '异步并发与过期响应',
  conditional_feature_flag_spec: '会话级功能开关与状态规则',
  cohort_dataset_variant: '留存数据集与渠道维度',
  scale_and_unobserved_nulls: '同期群规模与未观测值',
  segment_divergence_skew: '渠道间留存趋势分化',
  schema_domain_variant: '业务字段与日期列配置',
  subtle_csv_edge_fixtures: 'CSV 边界样本',
  internal_refactor_resilience: '内部重构后的兼容性',
  checkpoint_batch_variant: '创作检查点批次',
  multi_shard_tz_and_reopen_semantics: '跨时区分片与工单重开',
  business_hours_and_hold_deduction: '工作时段与挂起时间扣除',
  temporal_asof_and_slice_contract: '历史回放与时间切片',
  event_profile_variant: '活动信息与展示时区',
  env_flag_variant: '环境开关变量名',
  route_topology_and_isolation: '路由结构与隔离',
  cross_protocol_exception_and_lifecycle: '跨协议异常与生命周期',
  security_scope_accumulation: '逐层累积的权限范围',
  encoding_lookup_and_tail_mechanism: '分层编码与长尾类别处理',
  combinatorial_multihot_and_order: '多值特征组合与顺序',
  supervised_vocab_selection_contract: '监督式特征筛选',
  spec_coaching_granularity: '测试步骤提示详略',
  filtering_and_semver_complexity: '固件筛选与版本排序',
  rollout_drawer_and_focus_a11y: '批量下发与键盘焦点管理',
  legacy_suite_and_async_clipboard: '既有测试与异步剪贴板',
  revision_batch_variant: '员工手册修订批次',
  product_domain_variant: '帮助中心业务主题',
  pack_scale_and_multi_conflicts: '文档规模与多处冲突',
  dehint_and_cross_ref_integrity: '减少迁移提示与检查交叉引用',
  bin_count_and_dataset_variant: '分桶数量与数据集',
  scale_and_dirty_predictions: '预测数据规模与异常值',
  floating_boundary_and_empty_bins: '浮点边界与空桶',
  workload_and_capacity_variant: '查询负载与缓存容量',
  policy_params_variant: '营销活动规则',
  scale_and_dirty_csv: 'CSV 规模与数据清洗',
  retry_policy_variant: '默认重试次数与任务批次',
  fault_and_boundary_edges: '异常处理与边界条件',
  per_message_retry_override: '单条消息的重试上限',
  focus_pipeline_variant: '重点分析的执行链路',
  prompt_guidance: '题面中的定位提示',
  fact_granularity_gate: '事实完整性与行号精度',
  defect_diagnostic_coaching: '缺陷诊断提示',
  cascade_and_responsive_ledger: '样式层叠与响应式布局',
  interactive_log_and_disclosure: '日志交互与内容展开',
  dual_theme_and_contrast_guard: '双主题与对比度检查',
  policy_scale_and_join_complexity: '策略规模与跨表关联',
  context_triage_and_field_gate: '上下文分流与字段校验',
  runtime_parser_and_utc_window: '运行时解析与 UTC 时间窗口',
  incident_case_variant: '配置故障案例',
  product_notes_coaching: '产品评审提示',
  nulls_negation_and_array_eval: '空值、否定与数组判断',
  priority_pipeline_and_conflicts: '规则优先级与冲突处理',
  sdk_catalog_variant: 'SDK 版本与平台目录',
  nested_markdown_and_semver_catalog: '版本目录与变更说明',
  header_scenario_variant: '多值请求头业务场景',
  case_multivalue_invariants: '请求头大小写与多值一致性',
  whitebox_module_complexity: '被测模块的内部复杂度',
  legacy_suite_and_combinatorial_budget: '既有测试与组合覆盖预算',
  static_graph_and_constraint_diagnostics: '静态依赖图与约束诊断',
  cli_json_and_lockfile_drift_observability: '命令行 JSON 输出与锁文件差异',
  spec_answer_coaching: '规范中的答案提示',
  async_query_race_contract: '异步查询与响应乱序',
  sort_popstate_and_url_bounds: '排序、历史回退与网址参数边界',
  bulk_mutation_partial_conflict: '批量修改中的部分冲突',
}
