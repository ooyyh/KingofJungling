# 知识库索引

打野平台的知识库。所有文件都是纯文本，可被 UI 读取、可被 pipeline 引用。

```
kb/
├── INDEX.md            本文件
├── reverse/            逆向经验（各站点的协议/鉴权/绕法）
├── register/           注册机经验（邮箱池/验证码/风控）
├── fofa/               FOFA 查询经验（有效语法/踩坑）
├── proxy/              反向代理经验（协议适配/出口轮换）
├── targets/            已确认的免注册大厂清单
└── findings/           每轮扫描的产出归档
```

## 快速索引

### 已确认免注册（Lumo 型 / 大厂）
见 `targets/anonymous-bigtech.md`

### 逆向脚本（服务器 `/root/_research/`）
见 `reverse/research-index.md`

### FOFA 查询经验
见 `fofa/queries.md`

## 维护约定

- 每轮扫描产出的高价值发现，写进 `findings/YYYY-MM-DD.md`
- 新学到的手法，直接加进对应目录，一行一条
- 平台会读这些文件做提示（P2 起）
