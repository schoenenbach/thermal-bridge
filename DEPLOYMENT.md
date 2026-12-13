# Deployment Guide

## 1. Run Locally (Python)

If you have Python installed and the dependencies are set up:

```bash
python3 -m streamlit run streamlit_app/app.py
```
This will open the simulator in your browser at `http://localhost:8501`.

## 2. Run with Docker (Recommended for Sharing)

To let friends run it without installing Python/C++ compilers, send them the source (or a built image).

### Build the Image
```bash
docker build -t thermal-bridge-sim .
```

### Run the Container
```bash
docker run -p 8501:8501 thermal-bridge-sim
```
They can now access it at `http://localhost:8501`.

## 3. Hosting on a Server (VPS)

If you have a Linux server (DigitalOcean, Hetzner, AWS, etc.):

1.  **Install Docker** on the server.
2.  **Copy the project files** to the server (git clone or scp).
3.  **Build and Run** using the Docker commands above.
4.  (Optional) Use Nginx as a reverse proxy to serve on port 80/443.

## 4. Cloud Deployment (Streamlit Community Cloud)

1.  Push this repository to **GitHub**.
2.  Sign up for [Streamlit Community Cloud](https://streamlit.io/cloud).
3.  Connect your GitHub account and select your repository.
4.  Set the main file to `streamlit_app/app.py`. Keep `requirements.txt` and `packages.txt` at the repository root.

The app uses `backend/solver/build_solver.py` to build the optional native solver
when `backend/solver/thermal_solver_core.so` is missing. The SciPy steady-state
solver can run without this library.
