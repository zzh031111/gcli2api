# GCLI2API 增强版

> 将 GeminiCLI 转换为 OpenAI 和 GEMINI API 接口的增强版本

## 🚀 新增功能

### 1. 轮询机制替代轮换
- **随机轮询**: 使用加权随机算法，确保凭证调用分布均匀
- **失败重试**: 自动重试失败请求（最多5次），智能切换凭证
- **统计追踪**: 实时统计每个凭证的调用次数和成功率

### 2. 代理IP支持
- **独立配置**: 每个凭证可绑定独立的代理IP
- **多协议支持**: 支持SOCKS5、HTTP、HTTPS代理
- **自动应用**: 代理配置自动应用到所有API请求

### 3. 凭证健康管理
- **连接测试**: 一键测试凭证是否正常工作
- **失效隔离**: 失败凭证自动移至失效区
- **快速恢复**: 支持从失效区恢复凭证

### 4. 增强控制面板
- **统计面板**: 显示总调用次数、活跃凭证数等
- **分布图表**: 可视化展示调用分布情况
- **批量操作**: 支持批量测试、设置代理、恢复凭证

## 📁 项目结构

```
gcli2api/
├── src/
│   ├── credential_manager_v2.py  # 新的轮询版凭证管理器
│   ├── openai_router.py         # OpenAI兼容路由
│   ├── gemini_router.py         # Gemini原生路由
│   ├── web_routes.py           # Web控制面板路由
│   └── ...
├── front/
│   ├── control_panel_enhanced.html  # 增强版控制面板
│   └── ...
├── docker-compose.prod.yml      # 生产环境Docker配置
├── Dockerfile.prod              # 生产环境镜像
├── deploy.sh                    # 一键部署脚本
└── 部署文档.md                   # 详细部署指南
```

## 🔧 快速开始

### 本地开发

```bash
# 安装依赖
pip install -r requirements.txt

# 配置环境变量
cp .env.production .env
vim .env  # 修改密码

# 启动服务
python web.py
```

### Docker部署

```bash
# 一键部署
chmod +x deploy.sh
./deploy.sh

# 或手动部署
docker-compose -f docker-compose.prod.yml up -d
```

## 🌐 API使用

### OpenAI兼容格式

```python
import openai

client = openai.OpenAI(
    api_key="your_api_password",
    base_url="http://localhost:7861/v1"
)

response = client.chat.completions.create(
    model="gemini-2.5-pro",
    messages=[
        {"role": "user", "content": "Hello!"}
    ]
)
```

### 凭证管理API

```bash
# 测试凭证
curl -X POST http://localhost:7861/creds/test/credential.json \
  -H "Authorization: Bearer your_panel_password"

# 设置代理
curl -X POST http://localhost:7861/creds/set-proxy/credential.json \
  -H "Authorization: Bearer your_panel_password" \
  -H "Content-Type: application/json" \
  -d '{"proxy_url": "socks5://user:pass@host:port"}'

# 获取统计
curl http://localhost:7861/creds/statistics \
  -H "Authorization: Bearer your_panel_password"
```

## 📊 配置说明

### 环境变量

| 变量名 | 说明 | 示例 |
|--------|------|------|
| `API_PASSWORD` | API访问密码 | `your_secure_password` |
| `PANEL_PASSWORD` | 控制面板密码 | `another_secure_password` |
| `REDIS_URI` | Redis连接地址 | `redis://localhost:6379` |
| `PROXY` | 全局代理（可选） | `socks5://user:pass@host:port` |

### 凭证配置

1. **上传凭证**: 将Google OAuth JSON文件上传到 `data/creds/` 目录
2. **设置代理**: 通过控制面板或API为每个凭证设置独立代理
3. **测试连接**: 使用测试功能验证凭证是否正常

## 🚀 生产部署

### 宝塔面板部署

1. **安装宝塔面板和Docker**
2. **上传项目文件到网站目录**
3. **运行部署脚本**：
   ```bash
   cd /www/wwwroot/your-site
   chmod +x deploy.sh
   ./deploy.sh
   ```
4. **配置反向代理**：
   - 目标URL: `http://127.0.0.1:7861`
   - 发送域名: `$host`

### SSL证书配置

```bash
# 申请Let's Encrypt证书
certbot certonly --standalone -d api.yourdomain.com

# 配置Nginx SSL
# 参考 nginx/conf.d/gcli2api.conf
```

## 📈 监控与维护

### 健康检查

```bash
# 检查服务健康状态
curl http://localhost:7861/health

# 查看服务日志
docker-compose -f docker-compose.prod.yml logs -f
```

### 数据备份

```bash
# 备份凭证和配置
tar -czf backup-$(date +%Y%m%d).tar.gz data/

# 恢复备份
tar -xzf backup-20240101.tar.gz
```

## 🔒 安全建议

1. **使用强密码**: 确保API和面板密码足够复杂
2. **定期更新**: 定期更新凭证和代理配置
3. **限制访问**: 使用防火墙限制访问IP
4. **启用SSL**: 生产环境必须使用HTTPS

## 📝 更新日志

### v2.0.0 (2025-09-27)
- ✨ 实现凭证轮询机制
- ✨ 添加代理IP支持
- ✨ 增加凭证健康检查
- ✨ 增强控制面板UI
- 📦 完善Docker部署
- 📝 编写详细文档

## 📄 许可证

本项目采用 Cooperative Non-Commercial License (CNC-1.0)

仅供个人学习和非商业用途。

## 🙏 致谢

感谢原项目 [gcli2api](https://github.com/su-kaka/gcli2api) 的贡献者们。

---

**作者**: 增强版改造
**版本**: 2.0.0
**更新**: 2025-09-27