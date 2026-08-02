# 微舱平台自身容器化（可选，供有 Docker/Podman 的环境使用）
# 构建: docker build -t microcapsule:latest .
# 运行: docker run -d -p 8080:8080 -v microcapsule_data:/opt/microcapsule/data \
#         -v microcapsule_apps:/opt/microcapsule/apps microcapsule:latest
FROM python:3.10-slim

WORKDIR /opt/microcapsule

# 离线安装核心依赖（wheels/ 随镜像打入）
COPY requirements.txt .
COPY wheels/ wheels/
RUN pip install --no-cache-dir --no-index --find-links=wheels -r requirements.txt

COPY . .

# 运行时目录
RUN mkdir -p data apps uploads logs

EXPOSE 8080
CMD ["python", "-m", "uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080"]
