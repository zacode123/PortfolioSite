from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
import httpx
import os
import uuid
from datetime import datetime
from pymongo import MongoClient

# Config
GITHUB_USERNAME = "zacode123"
MONGO_URL = os.environ.get("MONGO_URL")
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN")  # optional

# MongoDB setup
mongo = None
contacts = None
if MONGO_URL:
    mongo = MongoClient(MONGO_URL)
    db = mongo["portfolio"]
    contacts = db["contacts"]

# FastAPI app
app = FastAPI(title="Zahid Arman Ahmed Portfolio API")

# Global HTTPX client
client = httpx.AsyncClient(timeout=8.0)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# GitHub headers
GITHUB_HEADERS = {
    "Accept": "application/vnd.github.v3+json"
}
if GITHUB_TOKEN:
    GITHUB_HEADERS["Authorization"] = f"token {GITHUB_TOKEN}"

# Health check
@app.get("/api/health")
async def health_check():
    return {"status": "healthy", "timestamp": datetime.utcnow().isoformat()}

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

# Specific repo stats
@app.get("/api/github/repos/{repo_name}")
async def get_repo_stats(repo_name: str):
    try:
        response = await client.get(
            f"https://api.github.com/repos/{GITHUB_USERNAME}/{repo_name}",
            headers=GITHUB_HEADERS
        )
        if response.status_code != 200:
            return {"stars": 0, "forks": 0, "watchers": 0}
        data = response.json()
        return {
            "stars": data.get("stargazers_count", 0),
            "forks": data.get("forks_count", 0),
            "watchers": data.get("watchers_count", 0),
            "language": data.get("language", "Unknown"),
            "description": data.get("description", "")
        }
    except Exception as e:
        print(f"Error fetching repo stats: {e}")
        return {"stars": 0, "forks": 0, "watchers": 0}

# Contact form
@app.post("/api/contact")
async def submit_contact(data: dict):
    try:
        contact_id = str(uuid.uuid4())
        data["id"] = contact_id
        data["created_at"] = datetime.utcnow()
        data["ip"] = os.environ.get("VERCEL_IP", "unknown")

        # Save to MongoDB if configured
        if contacts:
            contacts.insert_one(data)

        # Log submission
        print(f"Contact submission received: {data}")

        return {
            "success": True,
            "message": "Thank you for your message! I'll get back to you soon.",
            "id": contact_id
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))
