@echo off
rem admin dev 启动器（node 22 旁路，2026-12-29）：
rem 系统 node 24.15.0 下 vite dev 反复崩溃（exit 3221226505 = 0xC0000409 fail-fast，
rem 事件日志 RADAR_PRE_LEAK 指向 node.exe 内存失控）；项目 .node-version 钉 22.22.0，
rem MSI 禁止降级故旁路解包于 E:\node22。日后换系统 node 22 后可删除本文件改回 pnpm dev:ele。
set "PATH=E:\node22\PFiles64\nodejs;%PATH%"
cd /d "%~dp0"
pnpm dev:ele
