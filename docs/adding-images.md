# 新增一个镜像

## 1. 选一个明确的版本

本仓库只接受固定版本。可用的 tag 必须满足：

- 不是 `latest`，也不是任何会随上游发布而移动的别名 tag（`stable`、`main`、`v3`）。
- 是某个正式发布版本，例如 `1.31.8`、`v3.15.1`。
- 上游确实发布了该版本对应的 `linux/amd64` manifest。

查看上游现有 tag（以 quay.io 为例）：

```bash
skopeo list-tags docker://quay.io/prometheus/prometheus | jq -r '.Tags[]' | sort -V | tail
```

## 2. 取 digest（推荐）

钉死 digest 后，如果上游把同一个 tag 重新指向别的字节，同步会失败而不是悄悄
覆盖。取 digest 的方式与脚本一致——对原始 manifest 字节做哈希：

```bash
skopeo inspect --raw docker://quay.io/prometheus/prometheus:v3.15.1 \
  | sha256sum | cut -d' ' -f1
# macOS 上没有 sha256sum 时：| shasum -a 256 | cut -d' ' -f1
```

注意不要用 `skopeo inspect --format '{{.Digest}}'`：它会按当前主机平台去挑选
manifest，在 macOS（darwin/arm64）上对 Linux 镜像会直接报错；对 manifest list
也可能返回子 manifest 的 digest。脚本用的是"对原始 manifest 字节做哈希"，与
Registry 返回的 `Docker-Content-Digest` 一致。

输出是 64 位十六进制，前面补 `sha256:`。

镜像已经同步到 Harbor 后，也可以让工具从 target 读取 digest：

```bash
make digests ARGS="--category networking"
```

它只补缺失的 `versions[].digest`，已有 pin 不会被改写；如果 target digest 与
已有 pin 不一致，会报 drift 并失败。工作流 `update-digests.yaml` 会在 sync
成功后自动开 PR，人工 review 后合并。

## 3. 选择文件

按领域放进 `images/` 下已有的文件，不要新建"杂项"文件：

| 文件 | 内容 |
| --- | --- |
| `kubernetes.yaml` | Kubernetes 控制面、节点组件与集群插件 |
| `networking.yaml` | CNI、负载均衡、网关与数据面 |
| `storage.yaml` | Ceph、CSI sidecar 与卷供给 |
| `databases.yaml` | PostgreSQL / Redis 的 Operator、服务端与 exporter |
| `identity.yaml` | 身份提供者与认证服务 |
| `observability.yaml` | 指标、告警、面板与配置 reloader |
| `gpu.yaml` | NVIDIA GPU Operator 栈、驱动与设备插件 |
| `amd-gpu.yaml` | AMD GPU Operator 栈(ROCm controller/device plugin/KMM)与 ROCm PyTorch runtime |

确有必要新增领域时，新建 `images/<domain>.yaml`，`metadata.name` 必须与文件名
一致。新增文件不需要改任何 workflow：矩阵是按目录内容动态展开的。

## 4. 写条目

```yaml
    - name: my-image
      source: ghcr.io/org/my-image
      target: harbor.isuanova.com/mirrors/ghcr.io/org/my-image
      versions:
        - tag: v1.2.3
          digest: sha256:0123…      # 可选但推荐
```

要点：

- 删除旧 tag 前确认没有发布线还在 pin 它；当前不用的旧版本可以移除。
- `source` / `target` **不带** tag 或 digest，版本写在 `versions[]`。
- `target` 的第三段必须是源 Registry 主机名。
- 同一镜像需要保留多个版本时，直接列多个 `versions[]` 条目。
- 默认只断言 `linux/amd64`（`config/policies.yaml` 的
  `manifest.defaultPlatforms`）。断言是“必须存在”而不是“只复制”：
  `skopeo copy --all` 仍复制整个 manifest list，digest 与上游一致。
- 需要额外断言其他架构时，在镜像下覆盖 `platforms`：

  ```yaml
      platforms: [linux/amd64, linux/arm64]
  ```

- 某些厂商镜像使用**未压缩 OCI layer**。skopeo 推送到 registry（`docker://`）时
  默认会重新压缩这些 layer，manifest digest 随之变化；
  `--dest-oci-accept-uncompressed-layers` 只对 `oci:` transport 生效。集群只用
  amd64 时，可在 `spec.defaults` 或单个镜像下设置：

  ```yaml
  spec:
    defaults:
      multiarch: false
  ```

  `multiarch: false` 只复制 `linux/amd64` 单架构，并自动使用
  `skopeo copy --preserve-digests`，要求目标 manifest 与源 amd64 子 manifest
  逐字节一致。`versions[].digest` 必须写 **amd64 子 manifest 的 digest**（从源
  manifest list 的 amd64 条目取）。如果目标 registry 无法原样保存该 manifest，
  复制会明确失败，而不是写入一个 digest 不同的版本。

- 只有上游根本没有 amd64 manifest 时才会去掉 `linux/amd64`，这种情况请在 PR
  里说明原因——集群只有 amd64 节点。

## 5. 本地验证

```bash
make index                          # 重新生成 index.json（改完 images/ 后必跑）
make validate                       # 静态校验（含 index.json），无需凭据
make check-sources ARGS="--image my-image"   # 只读探测：tag 是否存在、架构是否齐全
make dry-run ARGS="--image my-image"         # 确认目标地址
```

`check-sources` 只读，不写 Harbor，可以放心在本地跑。

## 6. PR 检查清单

- [ ] `make index` 已执行，`index.json` 与清单一致
- [ ] `make validate` 通过
- [ ] `make check-sources` 通过（tag 存在、架构齐全）
- [ ] `index.json` 与清单一致
- [ ] 没有删除仍被发布线引用的旧 tag
- [ ] 目标路径包含源 Registry 主机名
- [ ] 没有引入 `latest`
- [ ] 生产镜像已钉 digest
- [ ] 合并到 `main` 后确认 Actions 的 Sync 报告为 `Mirrored` 或
      `Already up to date`，并记录了 digest

## 升级已有镜像

升级就是一次 PR：把旧 `tag`（及其 `digest`）替换成新版本。如果要保留旧版本供
尚未升级的集群继续拉取，就同时保留两条 `versions[]` 记录，等确认不再使用后再
用另一个 PR 删除。删除条目**不会**从 Harbor 删除镜像，清理是 Harbor 侧的独立
操作。
