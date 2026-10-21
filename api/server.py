from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
import httpx, os

# Config
GITHUB_USERNAME = "zacode123"
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN")

# FastAPI app
app = FastAPI(title="Zacode123 Portfolio Github Stats API")

# Global HTTPX client
client = httpx.AsyncClient(timeout=8.0)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["https://zacode123.vercel.app", "https://zahidarman.vercel.app"],
    allow_credentials=True,
    allow_methods=["GET"],
    allow_headers=["*"],
)

# GitHub headers
GITHUB_HEADERS = {
    "Accept": "application/vnd.github.v3+json",
    "Authorization": f"token {GITHUB_TOKEN}"
}

# Health check
@app.get("/api/health")
async def health_check():
    return {"status": "healthy"}

# GitHub stats
@app.get("/api/github/stats")
async def get_github_stats():
    try:
        user_response = await client.get(
            f"https://api.github.com/users/{GITHUB_USERNAME}",
            headers=GITHUB_HEADERS
        )
        if user_response.status_code != 200:
            return {"followers": 0, "public_repos": 0, "total_stars": 0, "total_forks": 0}

        user_data = user_response.json()
        repos_response = await client.get(
            f"https://api.github.com/users/{GITHUB_USERNAME}/repos?per_page=100",
            headers=GITHUB_HEADERS
        )

        total_stars = total_forks = 0
        if repos_response.status_code == 200:
            for repo in repos_response.json():
                total_stars += repo.get("stargazers_count", 0)
                total_forks += repo.get("forks_count", 0)

        return {
            "followers": user_data.get("followers", 0),
            "public_repos": user_data.get("public_repos", 0),
            "total_stars": total_stars,
            "total_forks": total_forks
        }
    except Exception as e:
        print(f"Error fetching GitHub stats: {e}")
        return {"followers": 0, "public_repos": 0, "total_stars": 0, "total_forks": 0}
