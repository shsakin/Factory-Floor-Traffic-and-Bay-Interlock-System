from fastapi import HTTPException


def api_error(status_code: int, code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"error": {"code": code, "message": message}},
    )


def map_error(error: HTTPException) -> dict:
    if isinstance(error.detail, dict) and "error" in error.detail:
        return error.detail
    return {"error": {"code": "HTTP_ERROR", "message": str(error.detail)}}
