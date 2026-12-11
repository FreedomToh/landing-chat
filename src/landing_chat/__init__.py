from landing_chat.bootstrap import Settings, create_app

if __name__ == "__main__":
    settings = Settings()
    app = create_app(settings=settings)

    import uvicorn

    uvicorn.run(
        app,
        host=settings.api_host,
        port=settings.api_port,
    )
