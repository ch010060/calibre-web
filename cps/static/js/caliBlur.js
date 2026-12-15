/* This file is part of the Calibre-Web (https://github.com/janeczku/calibre-web)
 *    Copyright (C) 2018-2019  hexeth
 *
 *  This program is free software: you can redistribute it and/or modify
 *  it under the terms of the GNU General Public License as published by
 *  the Free Software Foundation, either version 3 of the License, or
 *  (at your option) any later version.
 *
 *  This program is distributed in the hope that it will be useful,
 *  but WITHOUT ANY WARRANTY; without even the implied warranty of
 *  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
 *  GNU General Public License for more details.
 *
 *  You should have received a copy of the GNU General Public License
 *  along with this program. If not, see <http://www.gnu.org/licenses/>.
 */
$("body").addClass("blur");
$("body.stat").addClass("stats");
$("body.config").addClass("admin");
$("body.uiconfig").addClass("admin");
$("body.advsearch").addClass("advanced_search");
$("body.newuser").addClass("admin");
$("body.mailset").addClass("admin");
$("body > div.container-fluid > div > div.col-sm-10 > div.filterheader").attr("style","margin: 40px 0 !important; padding: 0 10px 0 40px !important;");


// Back button
curHref = window.location.href.split("/");
prevHref = document.referrer.split("/");
$(".navbar-form.navbar-left")
    .before('<div class="plexBack"><a href="' + encodeURI(document.referrer) + '"></a></div>');
if (history.length === 1 ||
    curHref[0] +
    curHref[1] +
    curHref[2] !=
    prevHref[0] +
    prevHref[1] +
    prevHref[2] ||
    $("body.root") > length > 0) {
    $(".plexBack").addClass("noBack");
}

//Weird missing a after pressing back from edit.
setTimeout(function () {
    if ($(".plexBack a").length < 1) {
        $(".plexBack").append('<a href="' + encodeURI(document.referrer) + '"></a>');
    }
}, 10);

// Home button
$(".plexBack").before('<div class="home-btn"></div>');
$("a.navbar-brand").clone().appendTo(".home-btn").empty().removeClass("navbar-brand");
/////////////////////////////////
// Start of Book Details Work //
///////////////////////////////

// Wrap book description in div container
if ($("body.book").length > 0) {

    description = $(".comments");
    bookInfo = $(".author").nextUntil("#decription");
    $("#decription").detach();
    $(".comments").detach();
    $(bookInfo).wrapAll('<div class="bookinfo"></div>');
//  $( 'h3:contains("Description:")' ).after( '<div class="description"></div>' );
    $(".languages").appendTo(".bookinfo");
    $(".hr").detach();
    if ($(".identifiers ").length > 0) {
        console.log(".identifiers length " + $(".identifiers").length);
        $('.identifiers').before('<div class="hr"></div>');
    } else {
        if ($(".bookinfo > p:first-child").length > 0) {
            console.log(".bookinfo > p:first-child length " + $(".bookinfo > p").length);
            $(".bookinfo > p:first-child").first().after('<div class="hr"></div>');
        } else {
            if ($('.bookinfo a[href*="/series/"]').length > 0) {
                console.log("series text found; placing hr below series");
                $('.bookinfo a[href*="/series/"]').parent().after('<div class="hr"></div>');
            } else {
                console.log("prepending hr div to top of .bookinfo");
                $(".bookinfo").prepend('<div class="hr"></div>');
            }
        }
    }
    $(".rating").insertBefore(".hr");
    $("#remove-from-shelves").insertAfter(".hr");
    $(description).appendTo(".bookinfo")
    /* if book description is not in html format, Remove extra line breaks
    Remove blank lines/unnecessary spaces, split by line break to array
    Push array into .description div. If there is still a wall of text,
    find sentences and split wall into groups of three sentence paragraphs.
    If the book format is in html format, Keep html, but strip away inline
    styles and empty elements */

    // If text is sitting in div as text node
    if ($(".comments:has(p)").length === 0) {
        newdesc = description.text()
            .replace(/^(?=\n)$|^\s*|\s*$|\n\n+/gm, "").split(/\n/);
        $(".comments").empty();
        $.each(newdesc, function (i, val) {
            $("div.comments").append("<p>" + newdesc[i] + "</p>");
        });
        $(".comments").fadeIn(100);
    }    //If still a wall of text create 3 sentence paragraphs.
    if ($(".comments p").length === 1) {
        if (description.context != undefined) {
            newdesc = description.text()
                .replace(/^(?=\n)$|^\s*|\s*$|\n\n+/gm, "").split(/\n/);
        } else {
            newdesc = description.text();
        }
        doc = nlp(newdesc.toString());
        sentences = doc.map((m) => m.out("text"));
        sentences[0] = sentences[0].replace(",", "");
        $(".comments p").remove();
        let size = 3;
        let sentenceChunks = [];
        for (var i = 0; i < sentences.length; i += size) {
            sentenceChunks.push(sentences.slice(i, i + size));
        }
        let output = '';
        $.each(sentenceChunks, function (i, val) {
            let preOutput = '';
            $.each(val, function (i, val) {
                preOutput += val;
            });
            output += "<p>" + preOutput + "</p>";
        });
        $("div.comments").append(output);
    } else {
        $.each(description, function (i, val) {
//      $( description[i].outerHTML ).appendTo( ".comments" );
            $("div.comments :empty").remove();
            $("div.comments ").attr("style", "");
        });
        $("div.comments").fadeIn(100);
    }

    // Sexy blurred backgrounds
    cover = $(".cover img").attr("src");
    $("#loader + .container-fluid")
        .prepend("<div class='blur-wrapper'></div>");
    $(".blur-wrapper")
        .prepend('<div><img alt="Blurred cover" class="bg-blur" src="' + cover + '"></div>');

    // Metadata Fields - Publishers, Published, Languages and Custom
    $('.publishers, .publishing-date, .real_custom_columns, .languages').each(function () {
        var splitText = $(this).text().split(':');
        var label = splitText.shift().trim();
        var value = splitText.join(':').trim();
        var class_value = ""
        // Preserve Links
        if ($(this).find('a').length) {
            value = $(this).find('a').first().removeClass();
        }
        // Preserve glyphicons
        if ($(this).find('span').length) {
            class_value = $(this).find('span').first().attr('class');
        }
        $(this).html('<span>' + label + '</span><span class="' + class_value + '"></span>').find('span').last().append(value);
    });

    // Keep the original anchors, forms, permission checks and Bootstrap menus together.
    // Moving a menu outside its button group breaks keyboard navigation and rotation.
    const toolbar = $(".book-meta > .btn-toolbar:first").attr("id", "gallery-toolbar");
    const actions = toolbar.children(".btn-group").addClass("gallery-actions");

    const paths = {
        shelf: "M4 5h11M4 11h11M4 17h6M17 13v8m-4-4h8",
        read: "M2 5q5-2 10 1 5-3 10-1v14q-5-2-10 1-5-3-10-1ZM12 6v14",
        seen: "M2 12Q6 5 12 5t10 7q-4 7-10 7T2 12ZM15 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
        download: "M12 3v12m-5-5 5 5 5-5M4 15v4q0 2 2 2h12q2 0 2-2v-4",
        more: "M5 12h.1M12 12h.1M19 12h.1",
        edit: "M15 5l4 4m-2-6 4 4-13 13-5 1 1-5Z",
        archive: "M3 4h18v4H3ZM5 8v12h14V8M10 12h4",
        send: "M3 10 21 3l-7 18-3-8Zm8 3L21 3",
        listen: "M3 14v-2a9 9 0 1 1 18 0v2M3 13h4v7H3ZM17 13h4v7h-4Z"
    };
    function galleryIcon(name) {
        return $("<svg aria-hidden='true' viewBox='0 0 24 24' width='24' height='24'>" +
            "<path d='" + paths[name] + "'/></svg>");
    }
    function styleGalleryButton(button, name, label) {
        if (!button.length) return;
        const text = label || button.text().trim();
        button.addClass("gallery-action gallery-" + name).attr({"aria-label": text, title: text})
            .empty().append(galleryIcon(name));
        if (name === "read") button.append(document.createTextNode(text));
    }

    // A single download is a direct link. Multiple formats use their own dropdown.
    $("#Download").remove();
    styleGalleryButton($("[id^=btnGroupDrop1]", actions), "download", toolbar.attr("data-download-label"));
    styleGalleryButton($("#sendbtn, #sendbtn2"), "send");
    styleGalleryButton($("#listenbtn, #listen-in-browser"), "listen");
    styleGalleryButton($("#readbtn, #read-in-browser"), "read", toolbar.attr("data-read-label"));
    $("#readbtn, #read-in-browser").parent().appendTo(actions);

    const readForm = $("#have_read_form").prependTo(actions);
    readForm.find("label").addClass("gallery-action").append(galleryIcon("seen"));
    $("#have_read_cb").attr("aria-label", readForm.find("span").text());
    $("#shelf-actions").prependTo(actions);
    styleGalleryButton($("#add-to-shelf"), "shelf");

    const edit = $("#edit_book");
    const archive = $("#archived_form");
    if (edit.length || archive.length) {
        const more = $("<div class='btn-group'></div>");
        const toggle = $("<button id='gallery-more' class='dropdown-toggle' type='button' " +
            "data-toggle='dropdown' aria-haspopup='true' aria-expanded='false'></button>").appendTo(more);
        styleGalleryButton(toggle, "more", toolbar.attr("data-more-label"));
        const menu = $("<ul class='dropdown-menu' aria-labelledby='gallery-more'></ul>").appendTo(more);
        if (edit.length) {
            edit.removeClass("btn btn-sm btn-primary").removeAttr("role").find(".glyphicon").remove();
            edit.prepend(galleryIcon("edit")).appendTo($("<li></li>").appendTo(menu));
        }
        if (archive.length) {
            archive.find("label").append(galleryIcon("archive"));
            archive.appendTo($("<li></li>").appendTo(menu));
        }
        const reader = actions.find(".gallery-read").parent();
        if (reader.length) more.insertBefore(reader);
        else actions.append(more);
    }

    // Keep one title, one set of actions and one grid across rotation and resizing.
    // Move the original nodes to preserve reader, preview and shelf handlers.
    const meta = toolbar.parent()[0];
    const pages = meta && meta.querySelector(".page-thumbnails");
    if (pages) {
        const single = meta.closest(".single");
        const summary = single.querySelector(".cover").parentElement;
        const info = document.createElement("div");
        info.className = "gallery-info";
        single.classList.add("comic-gallery");
        single.closest(".col-sm-10").classList.add("comic-pane");
        summary.className = "gallery-summary";
        meta.className = "book-meta";
        toolbar[0].prepend(meta.querySelector("#title"));
        const facts = meta.querySelector(".gallery-facts");
        const author = meta.querySelector(".author");
        const publisher = meta.querySelector(".publishers");
        if (author.textContent.trim()) {
            facts.querySelector(".gallery-author dd").append(...author.childNodes);
        } else {
            facts.querySelector(".gallery-author").remove();
        }
        author.remove();
        if (publisher) {
            facts.querySelector(".gallery-publisher dd").append(...publisher.lastElementChild.childNodes);
            publisher.remove();
        } else {
            facts.querySelector(".gallery-publisher").remove();
        }
        facts.hidden = false;
        info.append(facts, meta.querySelector(".bookinfo"));
        summary.appendChild(info);
        meta.append(summary, pages);

        // render() may have run already, or may still be waiting for the archive count.
        const count = facts.querySelector(".gallery-page-count");
        info.querySelectorAll(".real_custom_columns").forEach((field) => {
            if (!/^(pages|頁數|页数)$/i.test(field.firstElementChild.textContent.trim())) return;
            const value = field.lastElementChild.textContent.trim();
            const match = value.match(/^(\d+|\d{1,3}(?:,\d{3})+)\s*(?:頁|页|pages?)?$/i);
            if (count.hidden && value && !(match && /^0+$/.test(match[1]))) {
                count.querySelector("dd").textContent = match ? match[1] + count.dataset.unit : value;
                count.hidden = false;
            }
            field.remove();
        });
    }

    // Clone book rating for mobile view.
    $(".book-meta > .bookinfo > .rating").clone().insertBefore(".book-meta > .description").addClass("rating-mobile");
}

///////////////////////////////
// End of Book Details Work //
/////////////////////////////

/////////////////////////////////
//    Start of Global Work    //
///////////////////////////////

// Keep a single copy of the permission-filtered navigation across layouts.
(function setupGalleryNavigation() {
    const nav = document.querySelector(".row-fluid > .col-sm-2 > .navigation");
    const navbar = document.querySelector("body > .navbar .navbar-header");
    if (!nav || !navbar) return;
    navbar.parentElement.classList.add("with-sidebar-toggle");
    const sidebar = nav.parentElement;
    const wide = window.matchMedia("(min-width: 768px)");
    const portrait = window.matchMedia("(orientation: portrait)");
    const touch = window.matchMedia("(pointer: coarse)");
    const label = $(".navbar-toggle .sr-only").first().text();
    const trigger = $("<button id='gallery-navigation-toggle' type='button' aria-keyshortcuts='Control+b'>" +
        "<svg aria-hidden='true' viewBox='0 0 24 24' width='24' height='24'>" +
        "<rect x='3' y='4' width='18' height='16' rx='2'/><path d='M9 4v16'/></svg></button>")
        .attr({"aria-label": label, title: label + " (Ctrl+B)"}).prependTo(navbar)[0];
    sidebar.id = "library-sidebar";
    const preferences = {};
    let drawer;
    let useDrawer = false;

    function preferenceKey() {
        const account = nav.dataset.account ? nav.dataset.account + "." : "";
        return "caliBlur.sidebar." + account + (portrait.matches ? "portrait" : "landscape");
    }

    function setCollapsed(collapsed) {
        const changed = document.body.classList.contains("sidebar-collapsed") !== collapsed;
        document.body.classList.toggle("sidebar-collapsed", collapsed);
        trigger.setAttribute("aria-expanded", String(useDrawer ? drawer.open : !collapsed));
        // Sidebar changes resize the content pane without firing a window resize.
        if (changed) {
            $(".discover .row, .grid").each(function () {
                const grid = $(this).data("isotope");
                if (grid) grid.layout();
            });
        }
    }

    function createDrawer() {
        const dialog = $("<dialog id='gallery-navigation' closedby='any'></dialog>")
            .attr("aria-label", label).appendTo(document.body)[0];
        const header = $("<header></header>").appendTo(dialog);
        $(".navbar-brand").first().clone().removeClass("navbar-brand").appendTo(header);
        $("<button type='button' autofocus><svg aria-hidden='true' viewBox='0 0 24 24' width='24' height='24'>" +
            "<path d='M5 5l14 14M19 5 5 19'/></svg></button>")
            .attr("aria-label", $("#gallery-toolbar").attr("data-close-label") || label)
            .appendTo(header).on("click", () => dialog.close());
        dialog.addEventListener("close", () => {
            if (useDrawer) trigger.setAttribute("aria-expanded", String(dialog.open));
        });
        if (!("closedBy" in dialog)) {
            dialog.addEventListener("click", (event) => {
                if (event.target === dialog && event.clientX >= dialog.getBoundingClientRect().right) dialog.close();
            });
        }
        return dialog;
    }

    function syncGalleryNavigation() {
        if (drawer && drawer.open) drawer.close();
        useDrawer = wide.matches && (portrait.matches || nav.hasAttribute("data-account")) && touch.matches &&
            typeof HTMLDialogElement !== "undefined" && !!HTMLDialogElement.prototype.showModal;
        if (useDrawer && !drawer) drawer = createDrawer();
        if (useDrawer) {
            drawer.appendChild(nav);
            trigger.setAttribute("aria-haspopup", "dialog");
        } else {
            if (nav.parentElement !== sidebar) sidebar.appendChild(nav);
            trigger.removeAttribute("aria-haspopup");
        }
        trigger.setAttribute("aria-controls", useDrawer ? drawer.id : sidebar.id);
        document.body.classList.toggle("gallery-portrait", useDrawer);
        const key = preferenceKey();
        if (!(key in preferences)) {
            try {
                preferences[key] = localStorage.getItem(key) === "collapsed";
            } catch (error) {
                preferences[key] = false;
            }
        }
        setCollapsed(wide.matches && (useDrawer || preferences[key]));
    }

    trigger.addEventListener("click", () => {
        if (useDrawer) {
            drawer.showModal();
            trigger.setAttribute("aria-expanded", "true");
            return;
        }
        const key = preferenceKey();
        preferences[key] = !preferences[key];
        setCollapsed(preferences[key]);
        try {
            localStorage.setItem(key, preferences[key] ? "collapsed" : "expanded");
        } catch (error) {
            // Keep the in-memory preference when storage is disabled.
        }
    });
    document.addEventListener("keydown", (event) => {
        if (!event.ctrlKey || event.altKey || event.metaKey || event.shiftKey || event.key.toLowerCase() !== "b" ||
            event.isComposing || event.defaultPrevented || event.target.isContentEditable ||
            $(event.target).closest("input, textarea, select, [role='textbox']").length ||
            document.body.classList.contains("modal-open")) return;
        if (document.querySelector("dialog[open]") && !(drawer && drawer.open)) return;
        event.preventDefault();
        if (event.repeat) return;
        if (!wide.matches) {
            $(".navbar-toggle").first().trigger("click");
        } else if (useDrawer && drawer.open) {
            drawer.close();
        } else {
            if (sidebar.contains(document.activeElement)) trigger.focus();
            trigger.click();
        }
    });
    [wide, portrait, touch].forEach((query) => query.addEventListener("change", syncGalleryNavigation));
    window.addEventListener("pageshow", (event) => {
        if (event.persisted) {
            delete preferences[preferenceKey()];
            syncGalleryNavigation();
        }
    });
    syncGalleryNavigation();
})();

// Hide dropdown and collapse menus on click-off
$(document).mouseup(function (e) {
    var container = new Array();
    container.push($("#add-to-shelves").not("#gallery-toolbar #add-to-shelves"));
    container.push($(".navbar-collapse.collapse.in"));

    $.each(container, function (key, value) {
        if (!$(value).is(e.target) // if the target of the click isn't the container...
            && $(value).has(e.target).length === 0) // ... nor a descendant of the container
        {
            if ($(value).hasClass("dropdown-menu")) {
                $(value).hide();
            } else {
                if ($(value).hasClass("collapse")) {
                    $(value).collapse("toggle");
                }
            }
        }
    });
});

// Split path name to array and remove blanks
url = window.location.pathname

// Move create shelf
$("#nav_createshelf").prependTo(".your-shelves");

// Create drop-down for profile and move elements to it
$("#main-nav")
    .prepend('<li class="dropdown"><a href="#" class="dropdown-toggle profileDrop" data-toggle="dropdown" role="button" aria-haspopup="true" aria-expanded="false"><span class="glyphicon glyphicon-user"></span></a><ul class="dropdown-menu profileDropli"></ul></li>');
$("#top_user").parent().addClass("dropdown").appendTo(".profileDropli");
$("#nav_about").addClass("dropdown").appendTo(".profileDropli");
$("#register").parent().addClass("dropdown").appendTo(".profileDropli");
$("#logout").parent().addClass("dropdown").appendTo(".profileDropli");

// Remove the modals except from some areas where they are needed
bodyClass = $("body").attr("class").split(" ");
modalWanted = ["admin", "editbook", "config", "uiconfig", "me", "edituser"];

if ($.inArray(bodyClass[0], modalWanted) != -1) {
} else {
    $(" a:not(.dropdown-toggle) ")
        .removeAttr("data-toggle", "data-target", "data-remote");
}


// Add classes to global buttons
$("#top_tasks").parent().addClass("top_tasks");
$("#top_admin").parent().addClass("top_admin");
$("#form-upload").parent().addClass("form-upload");

// Search button work
$("input#query").focus(function () {
    $('form[role="search"]').addClass("search-focus");
});
$("input#query").focusout(function () {
    setTimeout(function () {
        $('form[role="search"]').removeClass("search-focus");
    }, 100);
});

// Check if dropdown goes out of viewport and add class

$(document).on("click", ".dropdown-toggle", function () {
    // Add .offscreen if part of container not visible
    $(".dropdown-menu:visible").filter(function () {
        return $(this).visible() === false;
    }).each(function () {
        $(this).addClass("offscreen");
    });
});

// Fade out content on page unload
// delegate all clicks on "a" tag (links)
/*$(document).on("click", "a:not(.btn-toolbar a, a[href*='shelf/remove'], .identifiers a, .bookinfo , .btn-group > a, #add-to-shelves a, #book-list a, .stat.blur a )", function () {

    // get the href attribute
    var newUrl = $(this).attr("href");

    // veryfy if the new url exists or is a hash
    if (!newUrl || newUrl[0] === "#") {
        // set that hash
        location.hash = newUrl;
        return;
    }

    now, fadeout the html (whole page)
      $( '.blur-wrapper' ).fadeOut(250);
    $(".row-fluid .col-sm-10").fadeOut(500,function () {
        // when the animation is complete, set the new location
        location = newUrl;
    });

    // prevent the default browser behavior.
    return false;
});*/

// Collapse long text into read-more
$("div.comments").readmore({
    collapsedHeight: 134,
    heightMargin: 45,
    speed: 300,
    moreLink: '<a href="#">READ MORE</a>',    // ToDo: make translateable
    lessLink: '<a href="#">READ LESS</a>',    // ToDo: make translateable
});
/////////////////////////////////
//     End of Global Work     //
///////////////////////////////

// Advanced Search Results
if($("body.advsearch").length > 0) {
  $("#loader + .container-fluid")
    .prepend("<div class='blur-wrapper'></div>");
  $("#add-to-shelves").insertBefore(".blur-wrapper");
  $('div[aria-label="Add to shelves"]').click(function () {
    $("#add-to-shelves").toggle();
  });
  $('#add-to-shelf').height("40px");
  function search_dropdownToggle() {
      if( $("#add-to-shelf").length) {
          topPos = $("#add-to-shelf").offset().top - 20;
      } else {
          topPos = 0
      }
      if ($('div[aria-label="Add to shelves"]').length > 0) {

          position = $('div[aria-label="Add to shelves"]').offset().left

          if (position + $("#add-to-shelves").width() > $(window).width()) {
              positionOff = position + $("#add-to-shelves").width() - $(window).width();
              adsPosition = position - positionOff - 5;
              $("#add-to-shelves").attr("style", "left: " + adsPosition + "px !important; right: auto;  top: " + topPos + "px");
          } else {
              $("#add-to-shelves").attr("style", "left: " + position + "px !important; right: auto;  top: " + topPos + "px");
          }
      }
  }

  search_dropdownToggle();

  $(window).on("resize", function () {
      search_dropdownToggle();
  });

}

// Author Page Background Blur
if ($("body.author").length > 0) {
    cover = $(".author-bio img").attr("src");
    $("#loader + .container-fluid")
        .prepend('<div class="blur-wrapper"></div>');
    $(".blur-wrapper").prepend('<img alt="Blurred author bio" class="bg-blur" src="' + cover + '">');
    // Place undefined cover images inside container
    if ($('.bg-blur[src="undefined"]').length > 0) {
        $(".bg-blur").before('<div class="bg-blur undefined-img"></div>');
        $("img.bg-blur").appendTo('.undefined-img');
    }
}

// Ereader Page - add class to iframe body on ereader page after it loads.
backurl = "../../book/" + url[2]
$("body.epub #title-controls")
    .append('<div class="epub-back"><input action="action" onclick="location.href=backurl; return false;" type="button" value="Back" /></div>')

$("body.stat .col-sm-10 p:first").insertAfter("#libs");

// Check if link is external and force _blank attribute
$(function () { // document ready
    $("a").filter(function () {
        return this.hostname && this.hostname !== location.hostname;
    }).each(function () {
        $(this).addClass("external").attr("target", "_blank");
    });
});

// Check if lists are empty and add class to buttons
if (!$("#gallery-toolbar").length && $.trim($("#add-to-shelves").html()).length === 0) {
    $("#add-to-shelf").addClass("empty-ul");
}

shelfLength = $("#add-to-shelves li").length;
emptyLength = 0;

$("#add-to-shelves").not("#gallery-toolbar #add-to-shelves").on("click", "li a", function () {
    console.log("#remove-from-shelves change registered");
    emptyLength++;

    setTimeout(function () {
        if (emptyLength >= shelfLength) {
            console.log("list is empty; adding empty-ul class");
            $("#add-to-shelf").addClass("empty-ul");
        } else {
            console.log("list is not empty; removing empty-ul class");
            $("#add-to-shelf").removeClass("empty-ul");
        }
    }, 100);
});

if ($.trim($('ul[aria-labelledby="read-in-browser"] li').html()).length === 0) {
    $("#read-in-browser").addClass("empty-ul");
}

// Shelf Buttons and Tooltips
if ($("body.shelf").length > 0) {
    $('div[data-target="#DeleteShelfDialog"]')
        .before('<div class=".btn-group shelf-btn-group"></div>')
        .appendTo(".shelf-btn-group")
        .addClass("delete-shelf-btn");

    $('a[href*="edit"]')
        .appendTo(".shelf-btn-group")
        .addClass("edit-shelf-btn");

    $('a[href*="order"]')
        .appendTo(".shelf-btn-group")
        .addClass("order-shelf-btn");
    $(".delete-shelf-btn").attr({
        "data-toggle-two": "tooltip",
        "title": $(".delete-shelf-btn").text(),     // "Delete Shelf"
        "data-placement": "bottom"
    })
        .addClass("delete-btn-tooltip");

    $(".edit-shelf-btn").attr({
        "data-toggle-two": "tooltip",
        "title": $(".edit-shelf-btn").text(),       // "Edit Shelf"
        "data-placement": "bottom"
    })
        .addClass("edit-btn-tooltip");

    $(".order-shelf-btn").attr({
        "data-toggle-two": "tooltip",
        "title": $(".order-shelf-btn").text(),      //"Reorder Shelf"
        "data-placement": "bottom"
    })
        .addClass("order-btn-tooltip");
}

// Rest of Tooltips
$(".home-btn > a").attr({
    "data-toggle": "tooltip",
    "title": $(document.body).attr("data-text"),    // Home
    "data-placement": "bottom"
})
    .addClass("home-btn-tooltip");

$(".plexBack > a").attr({
    "data-toggle": "tooltip",
    "title": $(document.body).attr("data-textback"), // Back
    "data-placement": "bottom"
})
    .addClass("back-btn-tooltip");

$("#top_tasks").attr({
    "data-toggle": "tooltip",
    "title": $("#top_tasks").text(),              // "Tasks"
    "data-placement": "bottom",
    "data-viewport": "#main-nav"
})
    .addClass("tasks-btn-tooltip");

$("#top_admin").attr({
    "data-toggle": "tooltip",
    "title": $("#top_admin").attr("data-text"),     // Settings
    "data-placement": "bottom",
    "data-viewport": "#main-nav"
})
    .addClass("admin-btn-tooltip");

$(".profileDrop").attr({
    "title": $("#top_user").attr("data-text"),      //Account
    "data-placement": "bottom",
    "data-toggle-two": "tooltip",
    "data-viewport": "#main-nav"
})
    .addClass("send-btn-tooltip dropdown");

$("#btn-upload").attr({
    "data-toggle": "tooltip",
    "title": $("#btn-upload").parent().text(),     // "Upload"
    "data-placement": "bottom",
    "data-viewport": "#main-nav"
})
    .addClass("upload-btn-tooltip");

$("#add-to-shelf").attr({
    "data-toggle-two": "tooltip",
    "title": $("#add-to-shelf").attr("aria-label") || $("#add-to-shelf").text(),
    "data-placement": "bottom",
    "data-viewport": ".btn-toolbar"
})
    .addClass("addtoshelf-btn-tooltip");

$("#have_read_cb").attr({
    "data-toggle": "tooltip",
    "title": $("#have_read_cb").attr("data-unchecked"),
    "data-placement": "bottom",
    "data-viewport": ".btn-toolbar"
})
    .addClass("readunread-btn-tooltip");

$("#have_read_cb:checked").attr({
    "data-toggle": "tooltip",
    "title": $("#have_read_cb").attr("data-checked"),
    "data-placement": "bottom",
    "data-viewport": ".btn-toolbar"
})
    .addClass("readunread-btn-tooltip");

$("#archived_cb").attr({
    "data-toggle": "tooltip",
    "title": $("#archived_cb").attr("data-unchecked"),
    "data-placement": "bottom",
    "data-viewport": ".btn-toolbar"
})
    .addClass("readunread-btn-tooltip");

$("#archived_cb:checked").attr({
    "data-toggle": "tooltip",
    "title": $("#archived_cb").attr("data-checked"),
    "data-placement": "bottom",
    "data-viewport": ".btn-toolbar"
})
    .addClass("readunread-btn-tooltip");

$("button#delete").attr({
    "data-toggle-two": "tooltip",
    "title": $("button#delete").text(),           //"Delete"
    "data-placement": "bottom",
    "data-viewport": ".btn-toolbar"
})
    .addClass("delete-book-btn-tooltip");

$("#have_read_cb").click(function () {
    if ($("#have_read_cb:checked").length > 0) {
        $(this).attr("data-original-title", $("#have_read_cb").attr("data-checked"));
    } else {
        $(this).attr("data-original-title", $("#have_read_cb").attr("data-unchecked"));
    }
});

$("#archived_cb").click(function () {
    if ($("#archived_cb:checked").length > 0) {
        $(this).attr("data-original-title", $("#archived_cb").attr("data-checked"));
    } else {
        $(this).attr("data-original-title", $("#archived_cb").attr("data-unchecked"));
    }
});

$('.btn-group[aria-label="Edit/Delete book"] a').attr({
    "data-toggle": "tooltip",
    "title": $("#edit_book").text(),               // "Edit"
    "data-placement": "bottom",
    "data-viewport": ".btn-toolbar"
})
    .addClass("edit-btn-tooltip");

$("#sendbtn").attr({
    "data-toggle": "tooltip",
    "title": $("#sendbtn").attr("data-text"),
    "data-placement": "bottom",
    "data-viewport": ".btn-toolbar"
})
    .addClass("send-btn-tooltip");

$("#sendbtn2").attr({
    "data-toggle-two": "tooltip",
    "title": $("#sendbtn2").attr("aria-label") || $("#sendbtn2").text(),
    "data-placement": "bottom",
    "data-viewport": ".btn-toolbar"
})
    .addClass("send-btn-tooltip");

$("#read-in-browser").attr({
    "data-toggle-two": "tooltip",
    "title": $("#read-in-browser").text(),
    "data-placement": "bottom",
    "data-viewport": ".btn-toolbar"
})
    .addClass("send-btn-tooltip");

$("#btnGroupDrop1").attr({
    "data-toggle-two": "tooltip",
    "title": $("#btnGroupDrop1").attr("aria-label") || $("#btnGroupDrop1").text(),
    "data-placement": "bottom",
    "data-viewport": ".btn-toolbar"
});

if ($("body.epub").length === 0) {
    $(document).ready(function () {
        $("[data-toggle='tooltip']").tooltip({container: "body", trigger: "hover"});
        $("[data-toggle-two='tooltip']").tooltip({container: "body", trigger: "hover"});
        $("#btn-upload").attr("title", " ");
    });


    $('[data-toggle-two="tooltip"]').click(function () {
        $('[data-toggle-two="tooltip"]').tooltip("hide");
    });

    $('[data-toggle="tooltip"]').click(function () {
        $('[data-toggle="tooltip"]').tooltip("hide");
    });
}

$("#read-in-browser a").attr("target", "");

if ($(".edit-shelf-btn").length > 1) {
    $(".edit-shelf-btn:first").remove();
}
if ($(".order-shelf-btn").length > 1) {
    $(".order-shelf-btn:first").remove();
}

$("#top_user > span.hidden-sm").clone().insertBefore(".profileDropli");
$(".navbar-collapse.collapse.in").before('<div class="sidebar-backdrop"></div>');

// Get rid of leading white space
recentlyAdded = $("#nav_new a:contains('Recently')").text().trim();
$("#nav_new a:contains('Recently')").contents().filter(function () {
    return this.nodeType === 3
}).each(function () {
    this.textContent = this.textContent.replace(" Recently Added", recentlyAdded);
});

// Change shelf textValue
shelfText = $(".shelf .discover h2:first").text().replace(":", " —").replace(/\'/g, "");
$(".shelf .discover h2:first").text(shelfText);

shelfText = $(".shelforder .col-sm-10 .col-sm-6.col-lg-6.col-xs-6 h2:first").text().replace(':', ' —').replace(/\'/g, "");
$(".shelforder .col-sm-10 .col-sm-6.col-lg-6.col-xs-6 h2:first").text(shelfText);


function mobileSupport() {
    if (!window.matchMedia("(min-width: 768px)").matches) {
        //Move menu to collapse
        $(".row-fluid > .col-sm-2:first").appendTo(".navbar-collapse.collapse:first");
        if ($(".sidebar-backdrop").length < 1) {
            $(".navbar-collapse.collapse:first").after("<div class='sidebar-backdrop'></div>");
        }
    } else {
        //Move menu out of collapse
        $(".col-sm-2:first").insertBefore(".col-sm-10:first");
        $(".sidebar-backdrop").remove();
    }
}

// LayerCake plug
if ($(" body.stat p").length > 0) {
    $(" body.stat p").append(" and <a href='https://github.com/leram84/layer.Cake/tree/master/caliBlur' target='_blank'>layer.Cake</a>");
    str = $(" body.stat p").html().replace("</a>.", "</a>");
    $(" body.stat p").html(str);
}
// Collect delete buttons in editbook to single dropdown
$(".editbook .text-center.more-stuff").prepend('<button id="deleteButton" type="button" class="btn btn-danger dropdown-toggle" data-toggle="dropdown" aria-haspopup="true" aria-expanded="false"><span class="glyphicon glyphicon-remove"></span>Delete Format<span class="caret"></span></button><ul class="dropdown-menu delete-dropdown"></ul>');

deleteButtons = $(".editbook .text-center.more-stuff a").removeClass("btn btn-danger").attr("type", "").get();

$(deleteButtons).detach();
$(".editbook .text-center.more-stuff h4").remove();
$.each(deleteButtons, function (i, val) {
    $("<li>" + deleteButtons[i].outerHTML + "</li>").appendTo(".delete-dropdown");
});

// Turn off bootstrap animations
$(function () {
    $.support.transition = false;
})

mobileSupport();

// Only call function once resize is complete
//var id;
$(window).on("resize", function () {
//  clearTimeout(id);
//  id = setTimeout(mobileSupport, 500);
    mobileSupport();
});

