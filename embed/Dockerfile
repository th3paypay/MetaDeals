# Image-embedding service for card matching (DINOv3 on the Spark's GPU)
FROM nvcr.io/nvidia/pytorch:26.07-py3
RUN pip install --no-cache-dir "transformers>=4.56" fastapi==0.124.4 "uvicorn[standard]==0.38.0" httpx==0.28.1 opencv-python-headless==4.12.0.88 timm==1.0.22 kornia==0.8.2 einops==0.8.1
WORKDIR /srv
COPY server.py /srv/server.py
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8000"]
