# E-007 人员及群组检索准入

| 候选 | 从官方资料已核对 | 独立测试安装还需验证 |
|---|---|---|
| SearchUser | SDK 使用 POST /v1.0/contact/users/search，支持 queryWord、offset 和 size。响应为用户 ID、hasMore、totalCount | 凭证类型、实际 scope、A/B 可见范围。展示姓名、部门之前独立校验通讯录详情权限 |
| SearchInnerGroups | SDK 使用 POST /v1.0/im/innerGroups/search，支持 searchKey、maxResults、userId。响应 model 为 groupInfos | userId 的作用、是否执行员工 ACL、分页或截断及机器人未入群的范围 |
| 企业内部群查询 | 专属钉钉应用权限，按企业范围检索 | 用于独立应用能力核对。企业可查范围不能用于代表员工具有个人可见权限 |

SDK 中存在方法不足以证明支持委托身份。当前合成实现由适配器显式报告覆盖，并调用当前员工可见性验证。候选目录 C05 和 C06 未开放给模型。带日期条件时适配器仍需证明实际应用过滤范围。

[人名检索 SDK](https://github.com/alibabacloud-sdk-php/dingtalk/blob/master/src/contact_1_0/Dingtalk.php) · [群组检索 SDK](https://github.com/alibabacloud-sdk-php/dingtalk/blob/master/src/im_1_0/Dingtalk.php) · [企业内部群查询](https://s.apifox.cn/apidoc/docs-site/467052/api-9093413)
