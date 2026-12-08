# campus-orbit-api

## 发布安卓更新包

后端提供公开的 App 更新接口（无需登录），作为 Agora 客户端在 GitHub Releases 之外的**兜底更新源**。客户端优先用 GitHub，只有 GitHub 不可用时才走这里（后端带宽有限）。

### 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/app/releases/android/latest` | 最新版本信息；没有发布时返回 404 `{"success": false, "reason": "no_release"}` |
| GET | `/api/app/releases/android/{version}/agora.apk` | 下载 APK，支持 Range（206）、ETag、Last-Modified |

`latest` 响应示例：

```json
{
  "success": true,
  "version": "1.0.10",
  "notes": "更新说明纯文本",
  "size": 91168634,
  "sha256": "...",
  "url": "/api/app/releases/android/1.0.10/agora.apk",
  "released_at": "2026-12-08T08:22:00Z"
}
```

`version` 只允许 `[0-9A-Za-z._-]+`，非法值返回 400，文件不存在返回 404。

### 目录结构

发布目录由环境变量 `APP_RELEASE_DIR` 指定，默认是 `<repo>/release_assets/android`（已加入 `.gitignore`）：

```
release_assets/android/
├── latest.json          # version, notes, size, sha256, released_at
├── 1.0.10/agora.apk
└── 1.0.9/agora.apk
```

### 发布脚本

```bash
uv run python scripts/publish_android_release.py <apk路径> [--notes-file <md>] [--version <v>] [--dir <发布目录>]

# 示例：版本号从文件名解析（Agora-android-v1.0.10.apk → 1.0.10）
uv run python scripts/publish_android_release.py dist/Agora-android-v1.0.10.apk --notes-file notes/1.0.10.md
```

脚本会计算 sha256 和 size，把 APK 复制到 `<dir>/<version>/agora.apk`，并写入 `<dir>/latest.json`（notes 取自文件内容，按 UTF-8 保存中文），最后打印需要上传或挂载的文件清单。

### 部署

二选一：

1. **docker compose 挂载目录（推荐）**：把服务器上的发布目录挂进容器，并设置环境变量：
   ```yaml
   services:
     api:
       environment:
         APP_RELEASE_DIR: /data/release_assets/android
       volumes:
         - /srv/agora/release_assets/android:/data/release_assets/android:ro
   ```
   发布新版时，只需把脚本输出的 `<version>/agora.apk` 和 `latest.json` 上传到宿主机目录，不用重启容器（接口每次请求都会读取 manifest）。
2. **拷贝文件后重启**：把文件拷进镜像或容器内的默认目录 `/app/release_assets/android`，然后重启服务。

建议先上传 APK，最后再上传 `latest.json`，这样客户端不会拿到指向一个还没上传完的文件的版本信息。

### 保留版本策略

保留最近 **两个** 版本（当前版本和上一版本，方便回滚以及断点续传中的客户端）。脚本**不会自动删除**旧版本，只会列出超出保留数量的目录，提示 owner 手动清理。
