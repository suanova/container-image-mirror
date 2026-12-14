# 修复 OCI manifest 里的 Docker layer media type

> 2026-12-14: t-head exporter 已切换为官方 ACK 镜像（Docker schema2），不再需要
> 本手册的 normalizer。本文保留给未来出现同类混合 media type 的厂商镜像。

## 症状

离线打包或用 `skopeo copy` 导出镜像 tar 时中止：

```
time="..." level=fatal msg="creating an updated image manifest: Unknown media type
during manifest conversion: \"application/vnd.docker.image.rootfs.diff.tar.gzip\""
```

`base-release` 的 `fetch-base-sources`、组件 `fetch-sources` 都走
`skopeo copy docker://... docker-archive:...`，任一层抛这个错，整个 base/组件发布
即失败。

## 原因

镜像的 manifest 是 **OCI**（`application/vnd.oci.image.manifest.v1+json`，
config 也是 OCI），但部分 layer descriptor 写的是 **Docker** media type。
`docker pull` 两种都接受，所以镜像能正常拉取；一旦导出成 `docker-archive`，
containers/image 必须把 OCI manifest 转成 Docker schema2，转换函数只认 OCI 层
类型，Docker 层类型落入 `default` 分支即报错（containers/image
`internal/image/oci.go` 的 `convertToManifestSchema2`）。

OCI spec 本身不允许 OCI manifest 里出现 Docker 层类型，所以这是**镜像构造缺陷**，
不是 skopeo 版本问题。修复要改镜像，不能在消费侧绕过：`--format oci`、
`--src-compress-format` 等只会换成别的错误（例如
`unsupported MIME type for decompression: application/vnd.docker.image.rootfs.diff.tar.gzip`）。

典型来源是"手工修过"的厂商镜像：base 层沿用 Docker media type，后追加的修复层是
OCI，拼成混合 manifest（`t-head/acs/gpu-prometheus-exporter-ppu` 就是这种）。

## 修复

用 `scripts/manual/normalize-docker-layers.py` 只改写 manifest 的 media type 字符串；
layer/config blob 的 digest 全部不变，推送时 registry 只收一个 manifest，不重传层，
也不重新压缩（`skopeo copy --format oci` 推 registry 会重新压缩，digest 会变）。

```bash
# 1. 把有问题的镜像拉成 OCI layout（OCI -> OCI 不触发任何转换）
skopeo copy --quiet \
  docker://harbor.isuanova.com/t-head/acs/gpu-prometheus-exporter-ppu@sha256:31114248... \
  oci:/tmp/ppu:source

# 2. 改写 layer media type，得到新的 manifest digest
scripts/manual/normalize-docker-layers.py normalize --layout /tmp/ppu --tag source

# 3. 推回同一个 tag（digest 会变，先用上面打印的 new digest 验证）
scripts/manual/normalize-docker-layers.py push --layout /tmp/ppu --tag source \
  --dest harbor.isuanova.com/t-head/acs/gpu-prometheus-exporter-ppu:<tag> \
  --authfile ~/.config/containers/auth.json

# 4. 验证导出不再报错
skopeo copy docker://harbor.isuanova.com/t-head/acs/gpu-prometheus-exporter-ppu:<tag> \
  docker-archive:/tmp/check.tar
```

第 3 步需要 Harbor 项目的 push 权限。`t-head` 项目没有 CI robot，手工执行时用
自己的凭据；`mirrors` 项目由本仓库的同步流程写入，不要手工 push。

## 改完之后

digest 变了，所有 pin 的地方都要同步更新（顺序很重要）：

1. **本仓库** `images/<category>.yaml` 的 `versions[].digest` 改成新 digest，
   `make index` 重新生成 `index.json`，与 YAML 同一个 PR 提交。
2. 本仓库的同步 workflow（`Sync images`）把新 digest 复制到 `mirrors/<...>`。
   `multiarch: false` 条目要求源和目标 amd64 manifest 逐字节一致，
   normalized manifest 是稳定的，复制后 digest 不变。
3. 下游 `cubestack-release` 的 `base/manifest.yaml` 由 installer baseline +
   本仓库 `index.json` 生成：先等 installer 的 `mirror-updated` 把
   `versions/base.yaml` 的 `mirror.commit` 推到包含新 index 的 commit，再由
   `baseline-updated` 重建 `base/manifest.yaml`。手工改 `base/manifest.yaml` 会在
   下一次生成时被覆盖。

## 检查其它镜像是否有同样问题

```bash
skopeo inspect --raw docker://<ref> | python3 -c '
import json, sys
m = json.load(sys.stdin)
if m.get("mediaType") == "application/vnd.oci.image.manifest.v1+json":
    bad = {l["mediaType"] for l in m.get("layers", []) if "docker.image" in l["mediaType"]}
    print("HYBRID", sorted(bad)) if bad else print("ok")
else:
    print("ok (non-OCI manifest)")
'
```
