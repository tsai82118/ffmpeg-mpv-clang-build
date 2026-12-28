# Security Policy / 安全性政策

## 1. Scope of This Repository / 本專案的安全維護範圍

本專案僅維護 **clean-room LLVM/Clang 工具鏈建置器、Shell-stage 建置配方、CI/CD 工作流程、容器打包與二進位加固驗證**。本專案不負責修復 FFmpeg、mpv 或其他上游第三方軟體本身的安全漏洞。

This repository maintains **clean-room LLVM/Clang toolchain builders, Shell-stage build recipes, CI/CD workflows, container packaging, and binary hardening verification only**.

### Upstream Security Contacts
- **FFmpeg Security:** https://ffmpeg.org/security.html
- **mpv Security:** https://github.com/mpv-player/mpv/security
- **LLVM Security:** https://llvm.org/docs/Security.html
- **Mozilla sccache Advisories:** https://github.com/mozilla/sccache/security

## 2. Reporting a Vulnerability / 漏洞回報方式

請勿在公開 Issues、Discussions 或 Pull Requests 揭露尚未修復的安全漏洞細節。請使用 GitHub Private Vulnerability Reporting：

1. 前往本倉庫的 **Security → Advisories**。
2. 選擇 **Report a vulnerability**。
3. 提供漏洞影響範圍、受影響標籤／commit、重現步驟與相關診斷資訊。

## 3. Supported Versions / 支援版本

| Release tag | Support status |
|---|---|
| `toolchain-latest` | Supported on a best-effort basis |
| `latest` *(M1+)* | Supported on a best-effort basis |
| `pgo-latest` *(M1+/M3)* | Supported on a best-effort basis |
| Historical date-based tags | Not supported |
