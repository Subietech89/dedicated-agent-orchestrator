from fastapi import FastAPI

app = FastAPI(title="{{project_name}} API")


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "project": "{{project_slug}}"}
