from fastapi import FastAPI


def create_app() -> FastAPI:
    return FastAPI(title="Notification Service (Technical Test)")


app = create_app()
