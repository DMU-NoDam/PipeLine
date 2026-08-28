from amebloService import app, service, AmebloService

if __name__ == "__main__":
    import uvicorn
    import os
    SERVICE_PORT = int(os.getenv("AMEBLO_PORT", "8108"))
    uvicorn.run(app, host="0.0.0.0", port=SERVICE_PORT)
