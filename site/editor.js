(() => {
  const recipeIds = ['congee', 'oatmeal', 'sushi', 'rice-pudding', 'brownie', 'druzhba', 'millet-porridge', 'buckwheat', 'pea-puree'];

  for (const id of recipeIds) {
    const section = document.getElementById(id);
    const edit = section.querySelector('.recipe-edit');
    const form = section.querySelector('.recipe-editor');
    const body = section.querySelector('.recipe-body');
    const status = section.querySelector('.recipe-status');
    const titleInput = form.elements.title;
    const textInput = form.elements.body_markdown;
    const save = form.querySelector('[type="submit"]');
    const cancel = form.querySelector('.recipe-cancel');
    const reload = form.querySelector('.recipe-reload');
    const endpoint = new URL(`api/recipes/${id}`, document.baseURI);
    let current;

    const busy = (pending) => {
      edit.disabled = save.disabled = cancel.disabled = reload.disabled = pending;
      titleInput.readOnly = textInput.readOnly = pending;
      form.setAttribute('aria-busy', String(pending));
    };
    const render = (recipe) => {
      section.querySelector(`#${id}-title`).textContent = recipe.title;
      body.innerHTML = recipe.body_html;
      document.querySelectorAll(`.contents a[href="#${id}"], .mobile-contents a[href="#${id}"], .recipe-links a[href="#${id}"]`).forEach((link) => {
        link.textContent = recipe.title;
      });
    };
    const fill = (recipe) => {
      current = recipe;
      titleInput.value = recipe.title;
      textInput.value = recipe.body_markdown;
      reload.hidden = true;
      render(recipe);
    };
    const close = () => {
      form.hidden = true;
      body.hidden = false;
      edit.hidden = false;
      edit.focus();
    };
    const load = async () => {
      busy(true);
      status.textContent = 'Загружаем рецепт…';
      try {
        const response = await fetch(endpoint, { cache: 'no-store' });
        if (!response.ok) throw new Error('load');
        fill(await response.json());
        form.hidden = false;
        body.hidden = true;
        edit.hidden = true;
        status.textContent = '';
        titleInput.focus();
      } catch {
        status.textContent = 'Не удалось загрузить рецепт. Проверьте соединение и попробуйте ещё раз. Ваш текст не потерян.';
      } finally {
        busy(false);
      }
    };

    edit.hidden = false;
    edit.addEventListener('click', load);
    cancel.addEventListener('click', () => {
      close();
      status.textContent = 'Изменения отменены.';
    });
    reload.addEventListener('click', () => {
      if (window.confirm('Загрузить сохранённую версию? Она заменит ваш текст в редакторе.')) load();
    });
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (save.disabled || !form.reportValidity()) return;
      busy(true);
      status.textContent = 'Сохраняем…';
      try {
        const response = await fetch(endpoint, {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            title: titleInput.value,
            body_markdown: textInput.value,
            version: current.version,
            store_epoch: current.store_epoch,
          }),
        });
        if (response.status === 409) {
          status.textContent = 'Версия рецепта изменилась. Ваш текст не потерян. Скопируйте нужные правки перед загрузкой сохранённой версии.';
          reload.hidden = false;
          return;
        }
        if (!response.ok) {
          status.textContent = response.status === 400
            ? 'Не удалось сохранить. Проверьте название и текст: поля не должны быть пустыми. Ваш текст остался в редакторе.'
            : 'Не удалось сохранить рецепт. Ваш текст остался в редакторе. Попробуйте ещё раз.';
          return;
        }
        current = await response.json();
        render(current);
        busy(false);
        close();
        status.textContent = 'Сохранено. Изменения видны всем после обновления страницы.';
      } catch {
        status.textContent = 'Не удалось подтвердить сохранение. Ваш текст остался в редакторе. Проверьте соединение и попробуйте ещё раз.';
      } finally {
        busy(false);
      }
    });
  }
})();
