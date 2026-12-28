FROM python:3.13-slim
RUN pip install --no-cache-dir boto3==1.42.0
COPY gardien.py /gardien.py
ENTRYPOINT ["python", "-I", "/gardien.py"]
