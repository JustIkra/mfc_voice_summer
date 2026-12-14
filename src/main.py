import uvicorn


def main() -> None:
    uvicorn.run("call_analytics.web:app", host="127.0.0.1", port=8000, proxy_headers=False)


if __name__ == "__main__":
    main()
