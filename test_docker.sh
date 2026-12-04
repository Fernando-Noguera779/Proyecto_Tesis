#!/bin/bash
#SBATCH --job-name=test_docker
#SBATCH --account=prj78_fnclust_system
#SBATCH --nodes=1
#SBATCH --ntasks=1
#SBATCH --time=00:05:00
#SBATCH --output=test_docker_%j.out

# Reemplaza "mi_imagen" por tu imagen real (ej. python:3.9, ubuntu:22.04, etc.)
# Reemplaza "/ruta/a/tu_script.py" por la ruta real de tu archivo en el host
docker run --rm -v $(pwd):/workspace -w /workspace python:3.9 python tu_script.py
