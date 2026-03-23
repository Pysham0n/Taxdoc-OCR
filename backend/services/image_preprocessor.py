import cv2
import numpy as np
from PIL import Image
from typing import Union
import logging

logger = logging.getLogger(__name__)

class ImagePreprocessor:
    """Preprocesses images for optimal OCR performance"""

    def __init__(self):
        pass
    
    def preprocess_for_ocr(self, image: Union[np.ndarray, Image.Image]) -> np.ndarray:
        """
        Improved preprocessing for tall receipts / documents.
        """
        if isinstance(image, Image.Image):
            image = np.array(image)

        # Convert to grayscale
        if len(image.shape) == 3:
            gray = cv2.cvtColor(image, cv2.COLOR_RGB2GRAY)
        else:
            gray = image.copy()

        # Limit both dimensions to avoid over-stretching tall receipts
        h, w = gray.shape
        max_dim = 1800
        if max(h, w) > max_dim:
            scale = max_dim / max(h, w)
            gray = cv2.resize(gray, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)

        # Denoise
        denoised = cv2.fastNlMeansDenoising(gray, None, h=10, templateWindowSize=7, searchWindowSize=21)

        # Contrast enhancement (CLAHE)
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        contrast = clahe.apply(denoised)

        # Adaptive thresholding
        binary = cv2.adaptiveThreshold(
            contrast,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            15,
            10
        )

        # Remove small borders (white margins)
        coords = cv2.findNonZero(255 - binary)
        if coords is not None:
            x, y, w, h = cv2.boundingRect(coords)
            binary = binary[y:y+h, x:x+w]

        # Mild morphological closing
        kernel = np.ones((1, 1), np.uint8)
        processed = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, kernel)

        # sharpening
        sharp = cv2.GaussianBlur(processed, (0, 0), 3)
        processed = cv2.addWeighted(processed, 1.5, sharp, -0.5, 0)

        return processed
    
    def _deskew(image):
        """
        Deskew an image by detecting the text orientation and rotating it.
        """

        # Invert colors so text = white (for angle detection)
        gray = cv2.bitwise_not(gray)

        # Threshold to get a clean binary image
        thresh = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)[1]

        # Get coordinates of all white pixels
        coords = np.column_stack(np.where(thresh > 0))
        if coords.shape[0] == 0:
            return image  # nothing to deskew

        # Get the angle of the minimum area bounding box
        angle = cv2.minAreaRect(coords)[-1]
        if angle < -45:
            angle = -(90 + angle)
        else:
            angle = -angle

        # Rotate the image to deskew
        (h, w) = image.shape[:2]
        center = (w // 2, h // 2)
        M = cv2.getRotationMatrix2D(center, angle, 1.0)
        rotated = cv2.warpAffine(image, M, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)

        return rotated


