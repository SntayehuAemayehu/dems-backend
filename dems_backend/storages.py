# dems_backend/storages.py
"""
One Cloudinary storage for EVERYTHING the project saves:
  * images  (jpg, png, webp, gif ...)  -> Cloudinary "image"
  * videos  (mp4, webm, mov ...)       -> Cloudinary "video"
  * anything else (pdf, doc, .seb, zip, csv ...) -> Cloudinary "raw"
"""
import os

import cloudinary
import cloudinary.uploader
from cloudinary_storage.storage import MediaCloudinaryStorage, RESOURCE_TYPES
from django.core.files.uploadedfile import UploadedFile
from django.utils.deconstruct import deconstructible

IMAGE_EXT = {'jpg', 'jpeg', 'jpe', 'png', 'gif', 'webp', 'bmp', 'tif', 'tiff',
             'svg', 'ico', 'avif', 'heic', 'heif'}
VIDEO_EXT = {'mp4', 'webm', 'mov', 'avi', 'mkv', 'm4v', 'mpeg', 'mpg', 'flv', 'wmv', '3gp', 'ogv'}


def _ext(name):
    return os.path.splitext(name)[1].lstrip('.').lower()


@deconstructible
class SmartCloudinaryStorage(MediaCloudinaryStorage):

    def _get_resource_type(self, name):
        ext = _ext(name)
        if ext in IMAGE_EXT:
            return RESOURCE_TYPES['IMAGE']
        if ext in VIDEO_EXT:
            return RESOURCE_TYPES['VIDEO']
        return RESOURCE_TYPES['RAW']

    def _save(self, name, content):
        name = self._normalise_name(name)
        name = self._prepend_prefix(name)
        content = UploadedFile(content, name)
        response = self._upload(name, content)
        public_id = response['public_id']
        # image/video public ids have no extension, raw ones already include it.
        # Keep the extension in the stored name so we can always tell the type again.
        if response.get('resource_type') in ('image', 'video') and response.get('format'):
            return f"{public_id}.{response['format']}"
        return public_id

    def _get_url(self, name):
        resource = cloudinary.CloudinaryResource(
            name,
            default_resource_type=self._get_resource_type(name),
        )
        return resource.url

    def delete(self, name):
        resource_type = self._get_resource_type(name)
        public_id = name if resource_type == 'raw' else os.path.splitext(name)[0]
        response = cloudinary.uploader.destroy(public_id, invalidate=True, resource_type=resource_type)
        return response.get('result') == 'ok'