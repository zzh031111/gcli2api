#!/bin/bash
# GCLI2API 部署脚本
# 用于宝塔面板或命令行快速部署

set -e

# 颜色输出
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

# 打印带颜色的消息
print_message() {
    echo -e "${GREEN}[INFO]${NC} $1"
}

print_error() {
    echo -e "${RED}[ERROR]${NC} $1"
}

print_warning() {
    echo -e "${YELLOW}[WARNING]${NC} $1"
}

# 检查是否为root用户
check_root() {
    if [ "$EUID" -ne 0 ]; then
        print_error "请使用root权限运行此脚本"
        exit 1
    fi
}

# 检查Docker是否安装
check_docker() {
    if ! command -v docker &> /dev/null; then
        print_warning "Docker未安装，正在安装..."
        curl -fsSL https://get.docker.com | bash
        systemctl start docker
        systemctl enable docker
        print_message "Docker安装完成"
    else
        print_message "Docker已安装"
    fi
}

# 检查Docker Compose是否安装
check_docker_compose() {
    if ! command -v docker-compose &> /dev/null; then
        print_warning "Docker Compose未安装，正在安装..."
        curl -L "https://github.com/docker/compose/releases/latest/download/docker-compose-$(uname -s)-$(uname -m)" -o /usr/local/bin/docker-compose
        chmod +x /usr/local/bin/docker-compose
        print_message "Docker Compose安装完成"
    else
        print_message "Docker Compose已安装"
    fi
}

# 创建必要的目录
create_directories() {
    print_message "创建数据目录..."
    mkdir -p data/creds data/logs data/config data/proxy
    chmod -R 755 data/
    print_message "数据目录创建完成"
}

# 配置环境变量
configure_env() {
    if [ ! -f .env ]; then
        if [ -f .env.production ]; then
            cp .env.production .env
            print_message "已复制生产环境配置模板"

            # 生成随机密码
            API_PASSWORD=$(openssl rand -base64 32)
            PANEL_PASSWORD=$(openssl rand -base64 32)
            JWT_SECRET=$(openssl rand -base64 48)

            # 替换密码
            sed -i "s/your_secure_api_password_here/$API_PASSWORD/g" .env
            sed -i "s/your_secure_panel_password_here/$PANEL_PASSWORD/g" .env
            sed -i "s/your_jwt_secret_key_here_please_change_this/$JWT_SECRET/g" .env

            print_message "已生成随机密码"
            echo -e "${GREEN}==========================================${NC}"
            echo -e "${GREEN}请记住以下密码信息：${NC}"
            echo -e "${YELLOW}API密码: $API_PASSWORD${NC}"
            echo -e "${YELLOW}控制面板密码: $PANEL_PASSWORD${NC}"
            echo -e "${GREEN}==========================================${NC}"

            # 保存密码到文件
            echo "API_PASSWORD=$API_PASSWORD" > credentials.txt
            echo "PANEL_PASSWORD=$PANEL_PASSWORD" >> credentials.txt
            echo "JWT_SECRET=$JWT_SECRET" >> credentials.txt
            chmod 600 credentials.txt
            print_message "密码已保存到 credentials.txt 文件"
        else
            print_error ".env.production 文件不存在"
            exit 1
        fi
    else
        print_message "使用现有的 .env 配置文件"
    fi
}

# 构建并启动服务
start_services() {
    print_message "构建Docker镜像（包含代理池管理功能）..."
    docker-compose -f docker-compose.prod.yml build --no-cache

    print_message "启动服务..."
    docker-compose -f docker-compose.prod.yml up -d

    # 等待服务启动
    sleep 10

    # 检查服务状态
    if docker-compose -f docker-compose.prod.yml ps | grep -q "Up"; then
        print_message "服务启动成功"
        print_message "检查镜像构建情况..."
        docker images | grep gcli2api
    else
        print_error "服务启动失败"
        docker-compose -f docker-compose.prod.yml logs
        exit 1
    fi
}

# 显示服务信息
show_info() {
    # 获取服务器IP
    SERVER_IP=$(curl -s http://ipinfo.io/ip)

    echo -e "\n${GREEN}==========================================${NC}"
    echo -e "${GREEN}GCLI2API 部署成功！${NC}"
    echo -e "${GREEN}==========================================${NC}"
    echo -e "控制面板地址: ${YELLOW}http://$SERVER_IP:7861/auth${NC}"
    echo -e "API端点地址: ${YELLOW}http://$SERVER_IP:7861/v1${NC}"
    echo -e ""
    echo -e "查看日志: ${YELLOW}docker-compose -f docker-compose.prod.yml logs -f${NC}"
    echo -e "停止服务: ${YELLOW}docker-compose -f docker-compose.prod.yml down${NC}"
    echo -e "重启服务: ${YELLOW}docker-compose -f docker-compose.prod.yml restart${NC}"
    echo -e "${GREEN}==========================================${NC}"
}

# 主函数
main() {
    print_message "开始部署 GCLI2API..."

    check_root
    check_docker
    check_docker_compose
    create_directories
    configure_env
    start_services
    show_info

    print_message "部署完成！"
}

# 处理命令行参数
case "${1}" in
    start)
        docker-compose -f docker-compose.prod.yml up -d
        print_message "服务已启动"
        ;;
    stop)
        docker-compose -f docker-compose.prod.yml down
        print_message "服务已停止"
        ;;
    restart)
        docker-compose -f docker-compose.prod.yml restart
        print_message "服务已重启"
        ;;
    logs)
        docker-compose -f docker-compose.prod.yml logs -f
        ;;
    status)
        docker-compose -f docker-compose.prod.yml ps
        ;;
    update)
        print_message "更新服务..."
        git pull
        docker-compose -f docker-compose.prod.yml build
        docker-compose -f docker-compose.prod.yml up -d
        print_message "更新完成"
        ;;
    *)
        main
        ;;
esac