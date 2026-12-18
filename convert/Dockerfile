# Image "convert": turns the pipeline's scene.ply into scene.usd for Isaac Sim 6 (ply_to_usd.py).
# Needs no GPU and no internet at run time. Built by isaac.sh / CodeBuild next to the pipeline's three images.
#
#   docker build -t umgebung-convert convert
#   docker run --rm -v /path/to/output:/out umgebung-convert /out/scene.ply /out/scene.usd
FROM python:3.12-slim

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt \
 && python -c "from pxr import UsdVol; UsdVol.ParticleField3DGaussianSplat"
COPY ply_to_usd.py /app/ply_to_usd.py

# runs under any user id (docker run --user ...)
ENV HOME=/tmp PYTHONUNBUFFERED=1
ENTRYPOINT ["python", "/app/ply_to_usd.py"]
