from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse, HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from fastapi.middleware.cors import CORSMiddleware
import os
import httpx
import base64
import uuid
import time
import json
from datetime import datetime
from dotenv import load_dotenv
from PIL import Image, ImageOps, ImageDraw, ImageFilter
from io import BytesIO
import asyncio

# Загружаем переменные из .env файла
load_dotenv()
import logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI()

# Добавляем CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # В продакшене лучше указать конкретные домены
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.mount("/static", StaticFiles(directory="static"), name="static")
app.mount("/images", StaticFiles(directory="images"), name="images")
templates = Jinja2Templates(directory="templates")

# Конфигурация Gemini API
GEMINI_MODEL = "gemini-2.5-flash-image"
GEMINI_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
API_KEY = os.getenv("GEMINI_API_KEY") or "AIzaSyABXLCOQx43FNOetOJNZNmxMhTmU33W7Rs"

# Временное отключение генерации изображений
ENABLE_IMAGE_GENERATION = True
IMAGE_GENERATION_MESSAGE = "🎨 Генерация изображений временно недоступна из-за ограничений API. Попробуйте позже."

# Папка для сохранения изображений
UPLOAD_FOLDER = 'images'
METADATA_FILE = os.path.join(UPLOAD_FOLDER, 'metadata.json')

if not os.path.exists(UPLOAD_FOLDER):
    os.makedirs(UPLOAD_FOLDER)

def load_metadata():
    """Загружает метаданные изображений"""
    if os.path.exists(METADATA_FILE):
        try:
            with open(METADATA_FILE, 'r', encoding='utf-8') as f:
                return json.load(f)
        except:
            return {}
    return {}

def save_metadata(metadata):
    """Сохраняет метаданные изображений"""
    try:
        with open(METADATA_FILE, 'w', encoding='utf-8') as f:
            json.dump(metadata, f, ensure_ascii=False, indent=2)
    except Exception as e:
        logger.error(f"Ошибка сохранения метаданных: {e}")

def add_image_metadata(filename, width, height, prompt, model, generation_time):
    """Добавляет метаданные для нового изображения"""
    metadata = load_metadata()
    metadata[filename] = {
        'width': width,
        'height': height,
        'prompt': prompt,
        'model': model,
        'generation_time': generation_time,
        'created': datetime.now().isoformat()
    }
    save_metadata(metadata)

@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})

async def fill_black_borders(img, prompt: str) -> Image.Image:
    """Заполняет черные полосы сгенерированным контентом"""
    if img.mode != 'RGB':
        img = img.convert('RGB')
    width, height = img.size
    black_threshold = 30
    # Определяем толщину черных полей путём сканирования краёв
    def scan_top():
        for y in range(height):
            if any(img.getpixel((x, y))[c] > black_threshold for x in range(width) for c in range(3)):
                return y
        return 0
    def scan_bottom():
        for y in range(height - 1, -1, -1):
            if any(img.getpixel((x, y))[c] > black_threshold for x in range(width) for c in range(3)):
                return height - 1 - y
        return 0
    def scan_left():
        for x in range(width):
            if any(img.getpixel((x, y))[c] > black_threshold for y in range(height) for c in range(3)):
                return x
        return 0
    def scan_right():
        for x in range(width - 1, -1, -1):
            if any(img.getpixel((x, y))[c] > black_threshold for y in range(height) for c in range(3)):
                return width - 1 - x
        return 0
    top_thick = scan_top()
    bottom_thick = scan_bottom()
    left_thick = scan_left()
    right_thick = scan_right()
    # Логируем толщины для отладки
    logger.info(f"Detected border thicknesses - top: {top_thick}px, bottom: {bottom_thick}px, left: {left_thick}px, right: {right_thick}px")
    if not (top_thick or bottom_thick or left_thick or right_thick):
        logger.info("Черные полосы не обнаружены")
        return img
    border_types = []
    if top_thick: border_types.append(f"top {top_thick}px")
    if bottom_thick: border_types.append(f"bottom {bottom_thick}px")
    if left_thick: border_types.append(f"left {left_thick}px")
    if right_thick: border_types.append(f"right {right_thick}px")
    border_desc = ", ".join(border_types)
    # Создаем маску для черных областей
    mask = Image.new('L', (width, height), 0)  # Черная маска
    mask_draw = ImageDraw.Draw(mask)
    
    # Закрашиваем белым только черные области
    if top_thick > 0:
        mask_draw.rectangle([0, 0, width, top_thick], fill=255)
    if bottom_thick > 0:
        mask_draw.rectangle([0, height - bottom_thick, width, height], fill=255)
    if left_thick > 0:
        mask_draw.rectangle([0, 0, left_thick, height], fill=255)
    if right_thick > 0:
        mask_draw.rectangle([width - right_thick, 0, width, height], fill=255)
    
    extend_prompt = f"Fill the white masked areas with appropriate content that seamlessly continues the scene. Do not alter the black areas. Keep the exact same image dimensions: {width}x{height} pixels. {prompt}"
    # Настройки прокси для fill_black_borders (опционально)
    proxy_url = os.getenv("HTTP_PROXY") or "http://E31cha:hxycdk@45.147.183.125:8000"

    # Генерация расширения через API с маской
    img_buffer = BytesIO()
    img.save(img_buffer, format='PNG')
    img_b64 = base64.b64encode(img_buffer.getvalue()).decode()
    
    mask_buffer = BytesIO()
    mask.save(mask_buffer, format='PNG')
    mask_b64 = base64.b64encode(mask_buffer.getvalue()).decode()
    
    payload = {
        "contents": [{
            "parts": [
                {"text": extend_prompt},
                {"inline_data": {"mime_type": "image/png", "data": img_b64}},
                {"inline_data": {"mime_type": "image/png", "data": mask_b64}}
            ]
        }]
    }
    headers = {"Content-Type":"application/json","x-goog-api-key": API_KEY}
    # Попытка с прокси и без
    for attempt in (0,):
        try:
            try:
                async with httpx.AsyncClient(proxy=proxy_url) as client:
                    resp = await client.post(GEMINI_URL, headers=headers, json=payload, timeout=60)
            except TypeError:
                async with httpx.AsyncClient() as client:
                    resp = await client.post(GEMINI_URL, headers=headers, json=payload, timeout=60)
            resp.raise_for_status()
            resp_json = resp.json()
            # Получаем расширенное изображение
            for candidate in resp_json.get("candidates", []):
                for part in candidate.get("content", {}).get("parts", []):
                    inline = part.get("inlineData") or part.get("inline_data")
                    if inline and inline.get("data"):
                        extended_data = base64.b64decode(inline['data'])
                        with Image.open(BytesIO(extended_data)) as new_img:
                            new_img = new_img.convert('RGB')
                            # Принудительно изменяем размер к исходному
                            new_img = new_img.resize((width, height), Image.Resampling.LANCZOS)
                            # Composite inpainted areas
                            result = img.copy()
                            result.paste(new_img, (0, 0), mask)
                            logger.info("Черные поля успешно заполнены через композитинг маски")
                            # Smoothing: blur the composited result to cover any small artifacts
                            blurred = result.filter(ImageFilter.GaussianBlur(radius=20))
                            result.paste(blurred, (0, 0), mask)
                            # Check if any black pixel remains
                            pixels = result.load()
                            found_black = False
                            for x in range(width):
                                for y in range(height):
                                    if all(pixels[x,y][c] < black_threshold for c in range(3)):
                                        found_black = True
                                        break
                                if found_black:
                                    break
                            if found_black:
                                logger.info("Черные поля остались, генерируем полное изображение для заполнения")
                                # Full regenerate as fallback
                                full_prompt = f"Generate full resolution image at {width}x{height} that matches: {prompt}"
                                b64 = await generate_image_with_retry(full_prompt)
                                full_data = base64.b64decode(b64)
                                with Image.open(BytesIO(full_data)) as full_img:
                                    return full_img.convert('RGB').resize((width, height), Image.Resampling.LANCZOS)
                            return result
            raise Exception("No extended image in response")
        except Exception as e:
            logger.error(f"Ошибка расширения черных полей: {e}")
            return img

async def generate_image_with_retry(prompt: str, max_retries: int = 3) -> str:
    """Генерирует изображение с повторными попытками при ошибках квоты"""
    for attempt in range(max_retries):
        try:
            # Формируем тело запроса для Gemini API
            payload = {
                "contents": [
                    {
                        "parts": [
                            { "text": prompt }
                        ]
                    }
                ]
            }

            headers = {
                "Content-Type": "application/json",
                "x-goog-api-key": API_KEY
            }

            # Настройки прокси (только если поддерживается)
            proxy_url = "http://E31cha:hxycdk@45.147.183.125:8000"
            
            # Проверяем, поддерживает ли httpx прокси
            try:
                # Пробуем создать клиент с прокси
                async with httpx.AsyncClient(proxy=proxy_url) as client:
                    resp = await client.post(GEMINI_URL, headers=headers, json=payload, timeout=60)
            except TypeError:
                # Если прокси не поддерживается, используем обычный клиент
                async with httpx.AsyncClient() as client:
                    resp = await client.post(GEMINI_URL, headers=headers, json=payload, timeout=60)
            
            if resp.status_code == 429:
                # Обрабатываем ошибку квоты
                error_data = resp.json()
                retry_after = 60  # По умолчанию 60 секунд
                
                # Пытаемся извлечь время ожидания из ошибки
                try:
                    details = error_data.get("error", {}).get("details", [])
                    for detail in details:
                        if detail.get("@type") == "type.googleapis.com/google.rpc.RetryInfo":
                            retry_info = detail.get("retryDelay", "")
                            if retry_info.endswith("s"):
                                retry_after = int(float(retry_info[:-1]))
                                break
                except:
                    pass
                
                if attempt < max_retries - 1:
                    logger.warning(f"Quota exceeded, retrying in {retry_after} seconds (attempt {attempt + 1}/{max_retries})")
                    await asyncio.sleep(retry_after)
                    continue
                else:
                    raise Exception(f"Quota exceeded after {max_retries} attempts")
            
            resp.raise_for_status()
            resp_json = resp.json()
            
            # Извлекаем изображение из ответа
            for candidate in resp_json.get("candidates", []):
                for part in candidate.get("content", {}).get("parts", []):
                    inline = part.get("inlineData") or part.get("inline_data")
                    if inline and inline.get("data"):
                        return inline["data"]
            
            raise Exception("No image in response")
                
        except httpx.HTTPStatusError as e:
            if e.response.status_code == 429:
                if attempt < max_retries - 1:
                    continue
                else:
                    raise Exception(f"HTTP Error: {e.response.status_code} — {e.response.text}")
            else:
                raise Exception(f"HTTP Error: {e.response.status_code} — {e.response.text}")
        except Exception as e:
            if attempt < max_retries - 1:
                logger.warning(f"Error on attempt {attempt + 1}, retrying: {e}")
                await asyncio.sleep(2 ** attempt)  # Exponential backoff
                continue
            else:
                raise

@app.post("/generate")
async def generate(request: Request):
    if API_KEY is None:
        logger.error("GEMINI_API_KEY not set")
        return JSONResponse({"error": "Server misconfiguration: GEMINI_API_KEY not set"}, status_code=500)
    
    # Проверяем, включена ли генерация изображений
    if not ENABLE_IMAGE_GENERATION:
        return JSONResponse({"error": IMAGE_GENERATION_MESSAGE}, status_code=503)
    
    try:
        data = await request.json()
        prompt = data.get("prompt")
        if not prompt:
            return JSONResponse({"error": "Prompt missing"}, status_code=400)

        # Используем функцию с повторными попытками
        img_b64 = await generate_image_with_retry(prompt)
        return JSONResponse({"image_b64": img_b64})
        
    except Exception as e:
        logger.exception("Unexpected error in generate")
        return JSONResponse({"error": f"Internal error: {str(e)}"}, status_code=500)

@app.post("/save_image")
async def save_image(request: Request):
    """Сохраняет изображение из base64 на сервере"""
    try:
        data = await request.json()
        image_b64 = data.get("image_b64")
        prompt = data.get("prompt", "Unknown prompt")
        width = data.get("width", 1024)
        height = data.get("height", 1024)
        
        if not image_b64:
            return JSONResponse({"error": "No image data provided"}, status_code=400)
        
        # Декодируем base64
        try:
            image_data = base64.b64decode(image_b64)
        except Exception as e:
            return JSONResponse({"error": f"Invalid base64 data: {str(e)}"}, status_code=400)
        
        # Создаем уникальное имя файла
        filename = f"image_{uuid.uuid4().hex[:8]}_{int(time.time())}.png"
        filepath = os.path.join(UPLOAD_FOLDER, filename)
        
        # Обрабатываем изображение с помощью PIL
        try:
            with Image.open(BytesIO(image_data)) as img:
                # Конвертируем в RGB если нужно
                if img.mode != 'RGB':
                    img = img.convert('RGB')
                
                original_size = img.size
                logger.info(f"Исходный размер изображения от Gemini: {original_size}")
                logger.info(f"Целевой размер: {width}x{height}")

                # Изменяем размер с сохранением пропорций БЕЗ обрезки
                # Вычисляем коэффициент масштабирования (уменьшаем, чтобы поместилось)
                ratio = min(width / original_size[0], height / original_size[1])
                new_size = (int(original_size[0] * ratio), int(original_size[1] * ratio))
                
                # Масштабируем изображение
                img = img.resize(new_size, Image.Resampling.LANCZOS)
                logger.info(f"Размер после масштабирования: {img.size}")
                
                # Создаем новое изображение целевого размера с черным фоном
                result = Image.new('RGB', (width, height), (0, 0, 0))
                
                # Вычисляем позицию для центрирования
                paste_x = (width - new_size[0]) // 2
                paste_y = (height - new_size[1]) // 2
                
                # Вставляем масштабированное изображение по центру
                result.paste(img, (paste_x, paste_y))
                logger.info(f"Изображение вставлено в позицию: ({paste_x}, {paste_y})")
                
                # Заполняем черные полосы сгенерированным контентом
                result = await fill_black_borders(result, prompt)
                
                logger.info(f"Финальный размер: {result.size}")

                # Сохраняем как PNG
                result.save(filepath, 'PNG')
                actual_width, actual_height = result.size
                
        except Exception as e:
            # Если PIL не может обработать, сохраняем как есть
            with open(filepath, 'wb') as f:
                f.write(image_data)
            actual_width, actual_height = width, height
        
        # Добавляем метаданные
        generation_time = 0  # Время генерации уже прошло
        add_image_metadata(filename, actual_width, actual_height, prompt, "Gemini 2.5 Flash", generation_time)
        
        # Размер файла
        file_size = os.path.getsize(filepath)
        
        return JSONResponse({
            "success": True,
            "filename": filename,
            "width": actual_width,
            "height": actual_height,
            "model": "Gemini 2.5 Flash",
            "generation_time": generation_time,
            "file_size": file_size,
            "prompt": prompt,
            "created": datetime.now().isoformat()
        })
        
    except Exception as e:
        logger.exception("Error saving image")
        return JSONResponse({"error": f"Error saving image: {str(e)}"}, status_code=500)

@app.get("/images")
async def list_images():
    """Возвращает список всех сгенерированных изображений"""
    try:
        metadata = load_metadata()
        images = []
        
        for filename in os.listdir(UPLOAD_FOLDER):
            if filename.endswith('.png'):
                filepath = os.path.join(UPLOAD_FOLDER, filename)
                if os.path.isfile(filepath):
                    file_size = os.path.getsize(filepath)
                    
                    # Получаем метаданные
                    img_metadata = metadata.get(filename, {})
                    
                    images.append({
                        'filename': filename,
                        'size': file_size,
                        'width': img_metadata.get('width', 'Unknown'),
                        'height': img_metadata.get('height', 'Unknown'),
                        'prompt': img_metadata.get('prompt', 'Unknown'),
                        'model': img_metadata.get('model', 'Unknown'),
                        'generation_time': img_metadata.get('generation_time', 0),
                        'created': img_metadata.get('created', 'Unknown')
                    })
        
        # Сортируем по дате создания (новые сначала)
        images.sort(key=lambda x: x['created'], reverse=True)
        
        return JSONResponse({'images': images})
        
    except Exception as e:
        logger.exception("Error listing images")
        return JSONResponse({"error": f"Error listing images: {str(e)}"}, status_code=500)

@app.get("/generated_images/{filename}")
async def serve_image(filename: str):
    """Отдает изображение по имени файла"""
    try:
        filepath = os.path.join(UPLOAD_FOLDER, filename)
        if os.path.exists(filepath):
            return FileResponse(filepath)
        else:
            raise HTTPException(status_code=404, detail="Image not found")
    except Exception as e:
        logger.exception(f"Error serving image {filename}")
        raise HTTPException(status_code=500, detail=f"Error serving image: {str(e)}")

@app.get("/download/{filename}")
async def download_image(filename: str):
    """Скачивание изображения"""
    try:
        filepath = os.path.join(UPLOAD_FOLDER, filename)
        if os.path.exists(filepath):
            return FileResponse(
                filepath, 
                media_type='application/octet-stream',
                filename=filename
            )
        else:
            raise HTTPException(status_code=404, detail="File not found")
    except Exception as e:
        logger.exception(f"Error downloading image {filename}")
        raise HTTPException(status_code=500, detail=f"Error downloading image: {str(e)}")

if __name__ == "__main__":
    import uvicorn
    print("🚀 Запуск веб-сервиса генерации изображений...")
    print("📱 Откройте браузер: http://localhost:8083")
    uvicorn.run(app, host="0.0.0.0", port=8083)