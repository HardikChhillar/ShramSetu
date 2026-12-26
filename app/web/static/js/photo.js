const SIDE = 800;

/** Shrink a chosen photo before upload: quicker on weak networks, and it drops location data. */
export function setUpPhoto(input, preview) {
  input.addEventListener('change', async () => {
    const file = input.files[0];
    preview.hidden = true;
    if (!file) return;
    try {
      const picture = await createImageBitmap(file, { imageOrientation: 'from-image' });
      const scale = Math.min(1, SIDE / Math.max(picture.width, picture.height));
      preview.width = Math.round(picture.width * scale);
      preview.height = Math.round(picture.height * scale);
      const pen = preview.getContext('2d');
      pen.fillStyle = '#fff';
      pen.fillRect(0, 0, preview.width, preview.height);
      pen.drawImage(picture, 0, 0, preview.width, preview.height);
      const blob = await new Promise((done) => preview.toBlob(done, 'image/jpeg', 0.82));
      const files = new DataTransfer();
      files.items.add(new File([blob], 'photo.jpg', { type: 'image/jpeg' }));
      input.files = files.files;
      preview.hidden = false;
    } catch { /* keep the original file; the server checks it */ }
  });
}
