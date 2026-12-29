from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    internal_service_key: str = "dev-internal-service-key-change-me-2026"
    backend_url: str = "http://backend:8080"
    ollama_base_url: str = "http://ollama:11434"
    ollama_model: str = "qwen3:1.7b"
    ollama_keep_alive: str = "-1"
    ollama_num_threads: int = 4
    ollama_ivr_timeout: float = 15.0
    ollama_ivr_num_ctx: int = 1024
    ollama_ivr_num_predict: int = 96
    ollama_ivr_num_predict_ta: int = 160
    ollama_admin_num_ctx: int = 1024
    ollama_admin_num_predict: int = 100
    ollama_admin_timeout: float = 20.0
    chroma_host: str = "chromadb"
    chroma_port: int = 8000
    embedding_model: str = "intfloat/multilingual-e5-base"
    whisper_model: str = "small"
    whisper_compute_type: str = "int8"
    whisper_cpu_threads: int = 4
    whisper_beam_size: int = 1
    whisper_cache_dir: str = "/models/whisper"
    tts_en_voice: str = "en-IN-NeerjaNeural"
    tts_ta_voice: str = "ta-IN-PallaviNeural"
    tts_speech_rate: str = "+10%"
    tts_tempo_factor: float = 1.10
    datasets_dir: str = "/datasets"
    eval_results_dir: str = "/datasets/eval_results"
    auto_ingest_kb: bool = True
    preload_models: bool = True

    class Config:
        env_file = ".env"
        extra = "ignore"


settings = Settings()
